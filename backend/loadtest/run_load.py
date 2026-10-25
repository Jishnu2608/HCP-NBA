"""Runs the stepped load test against the load server and summarises it per step.

    .venv/Scripts/python loadtest/run_load.py --label one-worker      (from backend/)

Needs the load server running (start_load_server.py). While Locust runs, PostgreSQL connections
of the load database are sampled every 2 s (by state and wait type), and the application's own
metrics are read before and after. Output in loadtest/.tmp/<label>/: Locust's CSV files,
db_samples.json, metrics_before.txt / metrics_after.txt and summary.json, which holds per step:
users, requests per second, median / p95 / p99 latency, error rate, and the busiest database
connection count. Prints the summary table.
"""

import argparse
import csv
import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

HERE = Path(__file__).resolve().parent
CREDS = json.loads((HERE / ".tmp" / "credentials.json").read_text())
ADMIN_URL = "postgresql+psycopg://nba_test@localhost:5432/postgres"


def metrics() -> str:
    """The application's metrics, or a note when the server is too busy to answer in time."""
    try:
        return _metrics()
    except Exception as exc:  # noqa: BLE001 - a busy server must not lose the run's results
        return "# metrics unavailable: " + type(exc).__name__ + chr(10)


def _metrics() -> str:
    req = urllib.request.Request(
        CREDS["base_url"] + "/api/metrics",
        headers={"Authorization": f"Bearer {CREDS['metrics_token']}"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=120) as r:
        return r.read().decode()


def sample_db(stop: threading.Event, out: list) -> None:
    engine = create_engine(ADMIN_URL, poolclass=NullPool)
    query = text(
        "SELECT state, coalesce(wait_event_type, '-') AS wait, count(*) FROM pg_stat_activity "
        "WHERE datname = 'nba_load' GROUP BY 1, 2"
    )
    while not stop.is_set():
        try:
            with engine.connect() as conn:
                rows = [dict(state=s or "-", wait=w, n=n) for s, w, n in conn.execute(query)]
            out.append({"t": time.time(), "rows": rows})
        except Exception as exc:  # noqa: BLE001 - sampling must not stop the run
            out.append({"t": time.time(), "error": type(exc).__name__})
        stop.wait(2)
    engine.dispose()


def summarise(history_csv: Path, samples: list, start: float) -> list[dict]:
    rows = [r for r in csv.DictReader(history_csv.open()) if r["Name"] == "Aggregated"]
    steps: dict[int, list[dict]] = {}
    for r in rows:
        steps.setdefault(int(r["User Count"]), []).append(r)
    out = []
    for users, group in sorted(steps.items()):
        if users == 0 or len(group) < 5:
            continue
        tail = group[len(group) // 3 :]  # skip the ramp at the start of each step
        last, first = tail[-1], tail[0]
        span = max(1.0, float(last["Timestamp"]) - float(first["Timestamp"]))
        requests = int(last["Total Request Count"]) - int(first["Total Request Count"])
        failures = int(last["Total Failure Count"]) - int(first["Total Failure Count"])
        t0, t1 = float(first["Timestamp"]), float(last["Timestamp"])
        window = [s for s in samples if t0 <= s["t"] <= t1 and "rows" in s]
        busiest = max(
            (sum(r["n"] for r in s["rows"] if r["state"] == "active") for s in window), default=0
        )
        total = max((sum(r["n"] for r in s["rows"]) for s in window), default=0)
        lock_waits = max(
            (sum(r["n"] for r in s["rows"] if r["wait"] == "Lock") for s in window), default=0
        )

        def pct(key: str, tail=tail) -> float:
            values = [float(r[key]) for r in tail if r[key] not in ("N/A", "", "0")]
            return round(sorted(values)[len(values) // 2], 0) if values else 0.0

        out.append({
            "users": users,
            "rps": round(requests / span, 1),
            "p50_ms": pct("50%"),
            "p95_ms": pct("95%"),
            "p99_ms": pct("99%"),
            "error_pct": round(100 * failures / requests, 2) if requests else 0.0,
            "db_connections": total,
            "db_active": busiest,
            "db_lock_waits": lock_waits,
        })  # fmt: skip
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    out_dir = HERE / ".tmp" / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "metrics_before.txt").write_text(metrics())
    samples: list = []
    stop = threading.Event()
    sampler = threading.Thread(target=sample_db, args=(stop, samples), daemon=True)
    start = time.time()
    sampler.start()
    code = subprocess.call([
        sys.executable, "-m", "locust", "-f", str(HERE / "locustfile.py"), "--headless",
        "--host", CREDS["base_url"], "--csv", str(out_dir / "locust"), "--csv-full-history",
        "--only-summary", "--loglevel", "WARNING",
    ])  # fmt: skip
    stop.set()
    sampler.join(timeout=10)
    (out_dir / "metrics_after.txt").write_text(metrics())
    (out_dir / "db_samples.json").write_text(json.dumps(samples))
    summary = summarise(out_dir / "locust_stats_history.csv", samples, start)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    columns = ("users", "rps", "p50_ms", "p95_ms", "p99_ms", "error_pct", "db_connections",
               "db_active", "db_lock_waits")  # fmt: skip
    print()
    print(" ".join(f"{c:>14}" for c in columns))
    for row in summary:
        print(" ".join(f"{row[c]:>14}" for c in columns))
    return code


if __name__ == "__main__":
    sys.exit(main())
