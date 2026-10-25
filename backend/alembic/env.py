from logging.config import fileConfig

from sqlalchemy import create_engine, text

from alembic import context
from app import models  # noqa: F401  (registers all tables on Base.metadata)
from app.core.config import DATABASE_FILES, get_settings
from app.core.db import Base, sqlite_file

config = context.config

if config.config_file_name is not None:
    # Keep loggers configured before a migration run in this process (the access log).
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def database_url() -> str:
    # `alembic -x url=...` overrides the app setting (used to check Postgres portability).
    return context.get_x_argument(as_dictionary=True).get("url") or get_settings().database_url


# Commands that change the schema or its recorded revision.
CHANGING = {"upgrade", "downgrade", "stamp"}
# One migration at a time per PostgreSQL database, whatever starts it (several replicas, a
# deploy job and an operator): a session-level advisory lock held for the whole run.
MIGRATION_LOCK = 72_640_001


def _command() -> str:
    cmd = getattr(config.cmd_opts, "cmd", None)
    return getattr(cmd[0], "__name__", "") if cmd else ""


def _profile(url: str) -> str:
    """Which profile a server database is: `-x profile=...`, or the configured profile when the
    URL is the configured one."""
    given = context.get_x_argument(as_dictionary=True).get("profile", "").strip().lower()
    if given:
        return given
    settings = get_settings()
    return settings.database_profile if url == settings.database_url else ""


def guard_traditional(url: str) -> None:
    """Schema changes go to the AI database (`NBA_DATABASE_PROFILE=ai`), never to the existing
    traditional database by accident. Override only on purpose: `-x allow_traditional=yes`.
    Reading commands (current, history, check) are not affected; neither is creating a new
    traditional database from scratch on a fresh clone (the file does not exist yet)."""
    name = _command()
    if name and name not in CHANGING:
        return
    if context.get_x_argument(as_dictionary=True).get("allow_traditional") == "yes":
        return
    path = sqlite_file(url)
    traditional = DATABASE_FILES["traditional"]
    if path is None:
        # A server database (PostgreSQL) labelled as the traditional profile gets the same
        # protection as the traditional file.
        if _profile(url) == "traditional":
            raise SystemExit(
                "Refusing to change the schema of a database labelled traditional. Pass "
                "-x allow_traditional=yes if this is really intended (back it up first)."
            )
        return
    if not path.exists() or path.resolve() != traditional.resolve():
        return
    raise SystemExit(
        f"Refusing to change the schema of the traditional database ({traditional}). "
        "Migrate the AI database instead (NBA_DATABASE_PROFILE=ai), or pass "
        "-x allow_traditional=yes if this is really intended (back it up first)."
    )


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=database_url().startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # A plain engine, not the application's: on SQLite the app turns foreign-key enforcement
    # on per connection, but batch migrations rebuild tables (copy, drop, rename) and that
    # cannot run while other tables hold enforced references to the one being rebuilt.
    url = database_url()
    guard_traditional(url)
    connectable = create_engine(url)
    sqlite = connectable.dialect.name == "sqlite"
    with connectable.connect() as connection:
        locked = connectable.dialect.name == "postgresql" and _command() in CHANGING
        if locked:
            connection.execute(text("SELECT pg_advisory_lock(:k)"), {"k": MIGRATION_LOCK})
            connection.commit()
        try:
            # Batch mode (table rebuilds) only where it is needed: SQLite cannot ALTER most
            # things in place. PostgreSQL gets plain ALTER statements.
            context.configure(
                connection=connection, target_metadata=target_metadata, render_as_batch=sqlite
            )
            with context.begin_transaction():
                context.run_migrations()
        finally:
            if locked:
                connection.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MIGRATION_LOCK})
                connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
