from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = REPO_ROOT / "data"
ENV_FILE = REPO_ROOT / ".env"
# The two local databases, chosen explicitly with NBA_DATABASE_PROFILE (never switched or
# created silently): the original one, and its copy where AI tables and AI work live.
DATABASE_FILES = {
    "traditional": DATA_DIR / "nba_demo.db",
    "ai": DATA_DIR / "nba_demodb_ai.db",
}


# Whether the request being handled came straight from this computer (set per request by
# http_security). Work outside a request, such as an operator command, runs on this computer.
request_from_this_computer: ContextVar[bool] = ContextVar(
    "request_from_this_computer", default=True
)
# Whether the request comes from a native (mobile) client, which sends `X-Client: mobile` and
# holds its session as a bearer token instead of a cookie (set per request by http_security).
request_is_mobile: ContextVar[bool] = ContextVar("request_is_mobile", default=False)

# The only model providers a process may be configured with (local inference, or none).
AI_PROVIDERS = frozenset({"ollama", "off"})
CLOUD_SETTINGS = ("ai_cloud_vendor", "ai_cloud_model", "ai_cloud_base_url", "ai_cloud_api_key_env")


class MissingSecret(RuntimeError):
    def __init__(self, env_name: str) -> None:
        super().__init__(
            f"{env_name} is not set. Run `python -m app.bootstrap` from the backend folder to "
            f"create it in {ENV_FILE.name}, or set it in the environment."
        )


class Settings(BaseSettings):
    """Runtime configuration. Override any field with an NBA_-prefixed env var or .env entry.

    No secret has a default in code. Secrets live only in the environment or in the
    git-ignored .env file, which `python -m app.bootstrap` creates with random values.
    """

    model_config = SettingsConfigDict(env_prefix="NBA_", env_file=ENV_FILE, extra="ignore")

    app_name: str = "MedevraView"
    environment: str = "local"

    # Which database: "traditional" (default, data/nba_demo.db) or "ai" (data/nba_demodb_ai.db,
    # the copy that holds the AI tables). With NBA_DATABASE_URL set to a PostgreSQL URL, the
    # profile names which of the two that database is (it decides migration guards and labels);
    # a SQLite URL together with a profile is refused. Outside a local run only PostgreSQL is
    # accepted, so a deployment can never start on a SQLite file by accident.
    database_profile: str = ""
    database_url: str = ""
    # Where attachment bytes live (app/storage). "database" is the only store in the POC; an
    # object-storage adapter would add another value once approved.
    attachment_store: str = "database"
    # PostgreSQL connection pool (per process) and safety limits. On PostgreSQL the request
    # threads are limited to the pool size (`request_threads`), so threads do not pile up
    # waiting for connections. A request can still hold its connection between the steps it
    # runs on different threads (dependencies, then the endpoint), so under overload a request
    # may find none free: after `db_pool_timeout_seconds` it is answered 503 with Retry-After.
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout_seconds: int = 10
    db_pool_recycle_seconds: int = 1800
    # Statements running longer than this are cancelled by PostgreSQL (0 = no limit).
    db_statement_timeout_ms: int = 0

    # --- Secrets: no defaults. Read them through `secret()`. ---
    jwt_secret: str | None = None
    # Password of the fixed administrator account (created by the generator and at start-up).
    admin_password: str | None = None
    # Shared password of the seeded demo accounts (cm01@nba.demo, rep01@nba.demo, ...).
    demo_password: str | None = None

    jwt_algorithm: str = "HS256"
    # scrypt cost for new password hashes: N = 2**this (17 = OWASP recommendation). Existing
    # hashes are upgraded on the next successful sign-in. Lower only for tests.
    password_hash_log_n: int = 17
    # Sessions: absolute lifetime and idle timeout (server-side, see auth/sessions.py).
    access_token_minutes: int = 480
    session_idle_minutes: int = 60

    # Origins allowed to send state-changing requests besides the request's own host
    # (comma-separated, e.g. "http://localhost:5173" for the Vite dev server).
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # Off only in tests. Limits are stored in the database, so every process shares them.
    rate_limit_enabled: bool = True
    # Reverse proxies whose X-Forwarded-For header is believed (comma-separated addresses or
    # CIDR ranges, e.g. "10.0.0.0/8"). Empty: the direct peer is the client and the header is
    # ignored. Never list a range that clients can reach the application from directly.
    trusted_proxies: str = ""
    # Background jobs (app/jobs.py, app/worker.py). "external": run `python -m app.worker`
    # beside the web server. "embedded": the web process hosts one worker thread (fine for a
    # single local process). "off": nothing runs jobs. Empty = embedded in a local run,
    # external otherwise.
    worker_mode: str = ""
    # How often a worker looks for queued jobs and for the scheduled daily cycle.
    worker_poll_seconds: float = 3.0
    # Logs: "json" (one JSON object per line) or "text"; empty = json outside a local run.
    log_format: str = ""
    log_level: str = "INFO"
    # Optional bearer token for a metrics scraper (GET /api/metrics). Without it, only a signed-in
    # account with engine:operate may read the metrics. A secret: set it in the environment only.
    metrics_token: str | None = None
    # Idempotent upkeep at start-up (administrator account, expired sessions, record backfills).
    # On PostgreSQL it runs under an advisory lock, so of several instances starting together
    # one does it. Set false where a separate job runs `python -m app.maintenance` instead.
    startup_maintenance: bool = True

    # Outreach drafting is deterministic and offline. "template" is the only accepted value:
    # the former external drafting provider was removed, and any other value stops start-up.
    llm_provider: str = "template"

    # Shared AI layer (app/ai). See docs/ai-architecture.md.
    # "ollama" = local model on this machine (default), "off" = no generation. "cloud" is
    # refused in this phase: no cloud adapter exists and none is selected, so nothing is ever
    # sent to a cloud API. Selected here on the server only; no automatic fallback between
    # providers.
    # Bulk approve-and-send: most recommendations one request may take (each re-checked).
    bulk_max_items: int = 50
    ai_provider: str = "ollama"
    ai_ollama_base_url: str = "http://127.0.0.1:11434"
    ai_ollama_model: str = "qwen3.5:9b-q4_K_M"
    ai_timeout_seconds: float = 180.0
    # Case Brief: "template" (default, no model call), "shadow" (the model runs, is checked
    # and audited, readers still see the template) or "prototype" (readers see model wording
    # that passed every check, marked as AI-generated and needing review).
    ai_case_brief_mode: str = "template"
    # Modes of every registered AI operation in one map, e.g. NBA_AI_OPERATION_MODES=
    # '{"case_brief": "shadow"}'. An entry here wins over a legacy per-operation setting such
    # as ai_case_brief_mode; an operation in neither runs as "template". Unknown values mean
    # "template" (fail closed).
    ai_operation_modes: dict[str, str] = {}
    # Operations switched off centrally: always "template", whatever their mode says.
    ai_operations_disabled: list[str] = []
    # At most this many AI generations queued or running at once (one local model).
    ai_max_active_jobs: int = 2
    # Generations kept per subject and operation (older rows are deleted; audit rows stay).
    ai_keep_generations: int = 5
    # Former cloud-provider settings. No cloud provider exists; any non-empty value stops
    # start-up, so a leftover configuration can never be mistaken for a working one.
    ai_cloud_vendor: str = ""
    ai_cloud_model: str = ""
    ai_cloud_base_url: str = ""
    ai_cloud_api_key_env: str = ""

    datagen_seed: int = 20260101
    # Directory of trained model files; empty = data/models. Shared by every instance.
    model_dir: str = ""

    admin_email: str = "admin@admin.com"
    # Set to false to seed the administrator only.
    seed_demo_accounts: bool = True
    demo_email_domain: str = "nba.demo"

    # Demo mode allows the on-screen one-time code when no mail server is configured.
    demo_mode: bool = True
    # Rebuilding the synthetic demo data (Admin > Reset). Off unless set explicitly, and refused
    # outside a local run whatever this says (see `demo_reset_allowed`).
    demo_reset_enabled: bool = False

    # MLR approval by one reviewer (owner decision 2026-11-30, temporary). When true, the same
    # qualified reviewer may sign off all three disciplines of a version; four-eyes (whoever
    # wrote a version never signs it) and qualifications still apply. Off by default: three
    # different reviewers (Master_Build rule 78). Restoring that is tracked in TODO.md.
    mlr_single_reviewer: bool = False

    # One-time codes are emailed when these are set (use an app password, never commit it).
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None

    otp_ttl_minutes: int = 10
    otp_max_attempts: int = 5
    otp_resend_seconds: int = 30
    verification_token_minutes: int = 30

    # Invitations for professional roles.
    invitation_ttl_hours: int = 72

    # Patient-HCP connections (clinical/connections.py; Master_Build rule 88). Starting values
    # for the POC, adjustable per deployment as legitimate use and abuse are observed.
    # Business quotas on patient-initiated requests (checked atomically with the insert):
    connection_max_pending: int = 3
    connection_weekly_requests: int = 5
    connection_decline_cooldown_days: int = 30
    # A patient's request nobody answered closes after this many days (it frees a pending slot
    # but never gives back weekly quota). Referrals follow the invitation deadline above.
    connection_request_ttl_days: int = 30
    # API burst guards (core/ratelimit.py), separate from the quotas:
    connection_request_burst: int = 3
    connection_request_burst_minutes: int = 10
    hcp_directory_searches_per_minute: int = 30
    # Referrals per HCP, on top of the general invitation limit (creations and reissues).
    referrals_per_day: int = 20
    # Abuse signals: this many cancellations or declines within a week pauses new requests for
    # `connection_throttle_hours` (audited; the account is never suspended).
    connection_churn_threshold: int = 3
    connection_decline_threshold: int = 3
    connection_throttle_hours: int = 24
    # Base of links in emails (set to a LAN address to open them on a phone).
    public_base_url: str = "http://localhost:8000"

    # Default age of adulthood. Jurisdictions with a different age override it in
    # core/jurisdiction.py. Invited professionals must be adults where they live; patients
    # below it may register and are flagged.
    minor_age: int = 18

    # --- Legal documents: facts only the operator can supply. Unset values appear in the
    # Privacy Policy and Terms as "[To be confirmed]" and keep the "draft" banner on. ---
    legal_controller_name: str | None = None
    legal_controller_address: str | None = None
    legal_privacy_email: str | None = None
    legal_dpo_contact: str | None = None
    legal_eu_representative: str | None = None
    legal_governing_law: str | None = None
    legal_hosting_region: str | None = None
    # Days within which privacy requests are answered (to be confirmed by counsel).
    privacy_response_days: int | None = None

    # Former opt-in for sending identifiable data to an external drafting provider. Nothing
    # is ever sent to an external model; true stops start-up.
    allow_external_identifiable_data: bool = False

    # What a newly verified account is given from the synthetic pool.
    signup_panel_patients: int = 30
    signup_panel_hcps: int = 15

    @model_validator(mode="after")
    def _local_inference_only(self) -> "Settings":
        """Application data never reaches an external language model. Refused at load time, so a
        process configured otherwise does not start (fail closed)."""
        if self.ai_provider.strip().lower() not in AI_PROVIDERS:
            raise ValueError(
                f"NBA_AI_PROVIDER must be one of {sorted(AI_PROVIDERS)}, not {self.ai_provider!r}: "
                "only the local Ollama model can be used."
            )
        if self.llm_provider.strip().lower() != "template":
            raise ValueError("NBA_LLM_PROVIDER must be 'template': drafting never calls a model.")
        cloud = [n for n in CLOUD_SETTINGS if getattr(self, n)]
        if cloud or self.allow_external_identifiable_data:
            names = [f"NBA_{n.upper()}" for n in cloud]
            if self.allow_external_identifiable_data:
                names.append("NBA_ALLOW_EXTERNAL_IDENTIFIABLE_DATA")
            raise ValueError(
                f"{', '.join(names)}: external model providers are not supported; "
                "remove the setting."
            )
        return self

    @model_validator(mode="after")
    def _resolve_database(self) -> "Settings":
        """One database, chosen explicitly. Nothing here falls back to another one."""
        profile = self.database_profile.strip().lower()
        if self.database_url:
            backend = self.database_url.split(":", 1)[0].split("+", 1)[0].lower()
            if backend == "sqlite" and profile:
                raise ValueError("Set NBA_DATABASE_PROFILE or a SQLite NBA_DATABASE_URL, not both.")
            if profile and profile not in DATABASE_FILES:
                raise ValueError(
                    f"NBA_DATABASE_PROFILE must be one of {sorted(DATABASE_FILES)}, "
                    f"not {profile!r}."
                )
            if backend != "postgresql" and not self.is_local:
                raise ValueError("Outside a local run the database must be PostgreSQL.")
            self.database_profile = profile
            return self
        if not self.is_local:
            raise ValueError(
                "Outside a local run set NBA_DATABASE_URL to a PostgreSQL database; the local "
                "SQLite files are for local runs only."
            )
        profile = profile or "traditional"
        if profile not in DATABASE_FILES:
            raise ValueError(
                f"NBA_DATABASE_PROFILE must be one of {sorted(DATABASE_FILES)}, not {profile!r}."
            )
        self.database_profile = profile
        self.database_url = f"sqlite:///{DATABASE_FILES[profile].as_posix()}"
        return self

    @property
    def database_label(self) -> str:
        """ "traditional", "ai", or "custom" for an explicit NBA_DATABASE_URL without a profile."""
        return self.database_profile or "custom"

    @property
    def database_backend(self) -> str:
        """ "sqlite" or "postgresql" (never the URL, which may carry credentials)."""
        return self.database_url.split(":", 1)[0].split("+", 1)[0].lower()

    @property
    def is_local(self) -> bool:
        return self.environment == "local"

    @property
    def cookie_secure(self) -> bool:
        """Cookies are Secure everywhere except a local run over plain http."""
        return not self.is_local

    @property
    def request_threads(self) -> int | None:
        """Threads for request handlers on PostgreSQL: no more than pooled connections, less
        the one an embedded worker uses. None elsewhere (the framework's default)."""
        if self.database_backend != "postgresql":
            return None
        return max(1, self.db_pool_size + self.db_max_overflow - (1 if self.embedded_worker else 0))

    @property
    def embedded_worker(self) -> bool:
        mode = self.worker_mode or ("embedded" if self.is_local else "external")
        return mode == "embedded"

    @property
    def demo_reset_allowed(self) -> tuple[bool, str]:
        """Whether this process may rebuild the demo data, and why not. Fail closed: only a
        local run with NBA_DEMO_RESET_ENABLED=true qualifies; no request can change this."""
        if not self.is_local:
            return False, "Demo reset is never available outside a local demo environment."
        if not self.demo_reset_enabled:
            return False, "Demo reset is switched off (NBA_DEMO_RESET_ENABLED is not true)."
        return True, ""

    @property
    def effective_log_format(self) -> str:
        chosen = self.log_format.strip().lower()
        if chosen in ("json", "text"):
            return chosen
        return "text" if self.is_local else "json"

    @property
    def show_development_codes(self) -> bool:
        """An on-screen one-time code is allowed only for a local run without a mail server, and
        only to a browser on this computer: never to another device on the network or to a
        request relayed by a proxy or tunnel, whatever the environment variables say."""
        return (
            self.demo_mode
            and self.is_local
            and not self.smtp_host
            and request_from_this_computer.get()
        )

    def secret(self, name: str) -> str:
        """A required secret, or a clear error naming the variable that is missing."""
        value = getattr(self, name)
        if not value:
            raise MissingSecret(f"NBA_{name.upper()}")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
