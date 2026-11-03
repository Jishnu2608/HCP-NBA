"""Structured logs and lightweight metrics, with no personal or secret data in either.

Logs (`configure_logging`): one line per event, JSON by default outside a local run
(NBA_LOG_FORMAT=json|text, NBA_LOG_LEVEL). Every line carries the request id of the request it
belongs to. A redaction filter runs on every record, from this application and from uvicorn:
email addresses, patient / HCP / recommendation identifiers, invitation and other long tokens,
and query strings are replaced before anything is written. The access log (logger `nba.access`)
records the route *template* (`/api/patients/{patient_id}`), never the address that was asked for,
so record ids and search text never reach a log.

Metrics (`METRICS`, rendered by `GET /api/metrics` in the Prometheus text format): requests by
method, route template and status class; a latency histogram per route; requests in flight;
server errors; database statements and time per request; process uptime. Labels are route
templates, methods and status classes only, so cardinality is bounded and no label can carry a
value someone typed. Counters live in each process: with several server processes, scrape each
one (or sum them); they reset on restart.
"""

import json
import logging
import re
import sys
import threading
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime

from sqlalchemy import event
from sqlalchemy.engine import Engine

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
_db_stats: ContextVar[list | None] = ContextVar("db_stats", default=None)

# --- Redaction ---------------------------------------------------------------------------------

_SECRET_PARAMS = r"(?i)\b(token|password|secret|code|otp|session|csrf)=([^\s&\"']+)"
_PATTERNS = (
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
    (re.compile(r"\b(PAT|HCP|NBA|CNT)_[A-Za-z0-9]+\b"), r"\1_[id]"),
    (re.compile(r"(/invite/)[^\s?\"']+"), r"\1[redacted]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[redacted]"),
    (re.compile(_SECRET_PARAMS), r"\1=[redacted]"),
    # Query strings carry search text (names) and filters: never logged.
    (re.compile(r"(/[^\s?\"']*)\?[^\s\"']*"), r"\1?[query]"),
    # Long opaque strings (session tokens, signed values): 32+ url-safe characters.
    (re.compile(r"\b[A-Za-z0-9_-]{32,}\b"), "[token]"),
)


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactFilter(logging.Filter):
    """Formats the record's message, redacts it, and drops the arguments (so no handler can
    format the raw values again)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not lose the record
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        return True


# --- Formatting -------------------------------------------------------------------------------

# Extra fields a log call may attach (logger.info("...", extra={...})); anything else is dropped.
EXTRA_FIELDS = ("event", "method", "route", "status", "duration_ms", "db_queries", "db_ms")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            line["request_id"] = rid
        for key in EXTRA_FIELDS:
            if hasattr(record, key):
                line[key] = getattr(record, key)
        if record.exc_info:
            line["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            line["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(line, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s %(message)s")

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802 - logging's name
        # One record, one line: CR and LF from request text (a decoded path, a header) are
        # escaped so they cannot start a forged line. A traceback is added after this, as is.
        line = super().formatMessage(record)
        return line.replace("\r", "\\r").replace("\n", "\\n")

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = " ".join(f"{k}={getattr(record, k)}" for k in EXTRA_FIELDS if hasattr(record, k))
        rid = request_id_var.get()
        return " ".join(p for p in (base, extras, f"request_id={rid}" if rid else "") if p)


_configured = False


class WindowsDisconnectFilter(logging.Filter):
    """Drops one known harmless message (care audit F-17): on Windows, asyncio's proactor
    reports a browser that closed its connection first as `Exception in callback
    _ProactorBasePipeTransport._call_connection_lost()` with `ConnectionResetError` (WinError
    10054) while shutting the socket down. The request had already completed; nothing failed.
    Only that exact pair is dropped: every other asyncio error, every other exception type and
    every application log record still passes."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "asyncio" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        benign = isinstance(exc, ConnectionResetError) and (
            "_ProactorBasePipeTransport._call_connection_lost" in record.getMessage()
        )
        return not benign


def configure_logging(log_format: str, level: str) -> None:
    """Installs one handler on the root logger and the redaction filter on every logger that
    writes (root and uvicorn's own, which do not propagate). Idempotent."""
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter() if log_format == "json" else TextFormatter())
    handler.addFilter(RedactFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    if sys.platform == "win32":
        logging.getLogger("asyncio").addFilter(WindowsDisconnectFilter())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).addFilter(RedactFilter())
        for h in logging.getLogger(name).handlers:
            h.addFilter(RedactFilter())
    _configured = True


# --- Metrics ---------------------------------------------------------------------------------

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


class _Histogram:
    __slots__ = ("counts", "sum", "count")

    def __init__(self) -> None:
        self.counts = [0] * len(BUCKETS)
        self.sum = 0.0
        self.count = 0

    def observe(self, value: float) -> None:
        for i, bound in enumerate(BUCKETS):
            if value <= bound:
                self.counts[i] += 1
        self.sum += value
        self.count += 1


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _family(out: list[str], name: str, kind: str, helptext: str, samples) -> None:
    out += [f"# HELP {name} {helptext}", f"# TYPE {name} {kind}"]
    for labels, value in samples:
        out.append(f"{name}{{{labels}}} {value}" if labels else f"{name} {value}")


def _histograms(out: list[str], name: str, helptext: str, data: dict) -> None:
    out += [f"# HELP {name} {helptext}", f"# TYPE {name} histogram"]
    for (method, route), h in sorted(data.items()):
        labels = f'method="{method}",route="{_esc(route)}"'
        for bound, count in zip(BUCKETS, h.counts, strict=True):
            out.append(f'{name}_bucket{{{labels},le="{bound}"}} {count}')
        out.append(f'{name}_bucket{{{labels},le="+Inf"}} {h.count}')
        out.append(f"{name}_sum{{{labels}}} {h.sum:.6f}")
        out.append(f"{name}_count{{{labels}}} {h.count}")


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started = time.time()
        self.requests: dict[tuple[str, str, str], int] = {}
        self.latency: dict[tuple[str, str], _Histogram] = {}
        self.db_per_request: dict[tuple[str, str], _Histogram] = {}
        self.db_statements_by_route: dict[tuple[str, str], int] = {}
        self.in_flight = 0
        self.db_statements = 0
        self.db_seconds = 0.0
        self.pool_timeouts = 0

    def start(self) -> None:
        with self._lock:
            self.in_flight += 1

    def finish(self, method: str, route: str, status: int, seconds: float, db: list) -> None:
        klass = f"{status // 100}xx"
        with self._lock:
            self.in_flight -= 1
            key = (method, route, klass)
            self.requests[key] = self.requests.get(key, 0) + 1
            self.latency.setdefault((method, route), _Histogram()).observe(seconds)
            self.db_per_request.setdefault((method, route), _Histogram()).observe(db[1])
            route_key = (method, route)
            self.db_statements_by_route[route_key] = (
                self.db_statements_by_route.get(route_key, 0) + db[0]
            )

    def pool_timeout(self) -> None:
        with self._lock:
            self.pool_timeouts += 1

    def statement(self, seconds: float) -> None:
        with self._lock:
            self.db_statements += 1
            self.db_seconds += seconds

    def render(self, extra: list[str] | None = None) -> str:
        out: list[str] = []
        with self._lock:
            requests = sorted(self.requests.items())
            errors = sum(n for (_, _, k), n in requests if k == "5xx")
            by_route = [
                (f'method="{m}",route="{_esc(r)}",status="{k}"', n) for (m, r, k), n in requests
            ]
            _family(
                out,
                "nba_http_requests_total",
                "counter",
                "HTTP requests by method, route template and status class.",
                by_route,
            )
            _family(
                out,
                "nba_http_server_errors_total",
                "counter",
                "Responses with a 5xx status.",
                [("", errors)],
            )
            _histograms(out, "nba_http_request_duration_seconds", "Request duration.", self.latency)
            _histograms(
                out,
                "nba_http_request_db_seconds",
                "Database time per request.",
                self.db_per_request,
            )
            _family(
                out,
                "nba_http_request_db_statements_total",
                "counter",
                "SQL statements run by requests to each route (many per request: N+1 queries).",
                [
                    (f'method="{m}",route="{_esc(r)}"', n)
                    for (m, r), n in sorted(self.db_statements_by_route.items())
                ],
            )
            _family(
                out,
                "nba_http_requests_in_flight",
                "gauge",
                "Requests being handled now.",
                [("", self.in_flight)],
            )
            _family(
                out,
                "nba_db_pool_timeouts_total",
                "counter",
                "Requests answered 503 because no database connection was free in time.",
                [("", self.pool_timeouts)],
            )
            _family(
                out,
                "nba_db_statements_total",
                "counter",
                "SQL statements executed.",
                [("", self.db_statements)],
            )
            _family(
                out,
                "nba_db_seconds_total",
                "counter",
                "Time spent in SQL statements.",
                [("", f"{self.db_seconds:.6f}")],
            )
            _family(
                out,
                "nba_process_uptime_seconds",
                "gauge",
                "Seconds since this process started.",
                [("", f"{time.time() - self.started:.0f}")],
            )
        out += extra or []
        return "\n".join(out) + "\n"


METRICS = Metrics()


@event.listens_for(Engine, "before_cursor_execute")
def _before(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
    conn.info.setdefault("nba_query_start", []).append(time.perf_counter())


@event.listens_for(Engine, "after_cursor_execute")
def _after(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
    starts = conn.info.get("nba_query_start")
    if not starts:
        return
    seconds = time.perf_counter() - starts.pop()
    METRICS.statement(seconds)
    stats = _db_stats.get()
    if stats is not None:
        stats[0] += 1
        stats[1] += seconds


# --- Request middleware ------------------------------------------------------------------------

_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
access_log = logging.getLogger("nba.access")


def route_template(scope) -> str:
    """The matched route's template, or a fixed label: never the requested address."""
    route = scope.get("route")
    if route is not None and getattr(route, "path", None):
        return route.path
    path = scope.get("path", "")
    if path.startswith("/api/"):
        return "unmatched"
    if path.startswith("/assets/"):
        return "/assets"
    return "page"


class ObservabilityMiddleware:
    """Request id (X-Request-ID, echoed; a client value is kept only if it is a plain id),
    timing, database time, metrics and one access-log line per API request."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        rid = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        rid_token = request_id_var.set(rid)
        db = [0, 0.0]
        db_token = _db_stats.set(db)
        state = {"status": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                message["headers"] = [*message.get("headers", []), (b"x-request-id", rid.encode())]
            await send(message)

        started = time.perf_counter()
        METRICS.start()
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            seconds = time.perf_counter() - started
            route = route_template(scope)
            METRICS.finish(scope["method"], route, state["status"], seconds, db)
            if scope.get("path", "").startswith("/api/") or state["status"] >= 400:
                level = logging.ERROR if state["status"] >= 500 else logging.INFO
                access_log.log(
                    level,
                    "request",
                    extra={
                        "event": "http_request",
                        "method": scope["method"],
                        "route": route,
                        "status": state["status"],
                        "duration_ms": round(seconds * 1000, 1),
                        "db_queries": db[0],
                        "db_ms": round(db[1] * 1000, 1),
                    },
                )
            _db_stats.reset(db_token)
            request_id_var.reset(rid_token)
