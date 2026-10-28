"""Database-level protection of history (audit FULL_AUDIT_v1, P1-02). PostgreSQL only.

- `history_archive`: no DELETE or TRUNCATE, ever, and no UPDATE except inside a transaction
  that erases a patient account (`allow_erasure` sets the transaction-local flag
  `nba.erasure`): erasure anonymises the deleted person's identifiers in archived copies the
  same way it does in `audit_log` (Master_Build section 8).
- `audit_log`: no TRUNCATE; DELETE only inside a transaction that first archived the rows
  (`archive_history` sets the transaction-local flag `nba.history_archived`). UPDATE stays allowed:
  account erasure anonymises a deleted patient's rows in place (Master_Build section 8).

The same statements are applied by the migration that creates `history_archive` and, for
schemas built with `create_all` (tests), by a metadata event, so both paths end up identical.
SQLite has no equivalent; there the application code is the control (`app/history.py`).
"""

from sqlalchemy import event, text

from app.core.db import Base

ARCHIVED_FLAG = "nba.history_archived"
ERASURE_FLAG = "nba.erasure"

# The archive trigger function. The migration that introduced the erasure exception replaces
# the function in place with this text; the triggers themselves stay as they are.
ARCHIVE_FUNCTION = """
    CREATE OR REPLACE FUNCTION nba_history_archive_immutable() RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'UPDATE' AND coalesce(current_setting('nba.erasure', true), '') = 'yes' THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION USING MESSAGE = 'history_archive is append-only (' || TG_OP || ' refused)';
    END;
    $$ LANGUAGE plpgsql
    """
# The function before the erasure exception (the downgrade of that migration).
STRICT_ARCHIVE_FUNCTION = """
    CREATE OR REPLACE FUNCTION nba_history_archive_immutable() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION USING MESSAGE = 'history_archive is append-only (' || TG_OP || ' refused)';
    END;
    $$ LANGUAGE plpgsql
    """

STATEMENTS = (
    ARCHIVE_FUNCTION,
    """
    CREATE OR REPLACE FUNCTION nba_audit_log_protected() RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'TRUNCATE' THEN
            RAISE EXCEPTION 'audit_log cannot be truncated';
        END IF;
        IF coalesce(current_setting('nba.history_archived', true), '') <> 'yes' THEN
            RAISE EXCEPTION 'audit_log rows can be deleted only after they are archived';
        END IF;
        RETURN OLD;
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS history_archive_immutable ON history_archive",
    """
    CREATE TRIGGER history_archive_immutable BEFORE UPDATE OR DELETE ON history_archive
    FOR EACH ROW EXECUTE FUNCTION nba_history_archive_immutable()
    """,
    "DROP TRIGGER IF EXISTS history_archive_no_truncate ON history_archive",
    """
    CREATE TRIGGER history_archive_no_truncate BEFORE TRUNCATE ON history_archive
    FOR EACH STATEMENT EXECUTE FUNCTION nba_history_archive_immutable()
    """,
    "DROP TRIGGER IF EXISTS audit_log_protected ON audit_log",
    """
    CREATE TRIGGER audit_log_protected BEFORE DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION nba_audit_log_protected()
    """,
    "DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log",
    """
    CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION nba_audit_log_protected()
    """,
)

DROP_STATEMENTS = (
    "DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log",
    "DROP TRIGGER IF EXISTS audit_log_protected ON audit_log",
    "DROP TRIGGER IF EXISTS history_archive_no_truncate ON history_archive",
    "DROP TRIGGER IF EXISTS history_archive_immutable ON history_archive",
    "DROP FUNCTION IF EXISTS nba_audit_log_protected()",
    "DROP FUNCTION IF EXISTS nba_history_archive_immutable()",
)


def install(connection) -> None:
    """Applies the guards on a PostgreSQL connection (no-op elsewhere)."""
    if connection.dialect.name != "postgresql":
        return
    for statement in STATEMENTS:
        connection.exec_driver_sql(statement)


def _after_create(target, connection, **_):
    tables = {t.name for t in target.sorted_tables}
    if {"history_archive", "audit_log"} <= tables:
        install(connection)


event.listen(Base.metadata, "after_create", _after_create)


def allow_erasure(db) -> None:
    """Lets this transaction anonymise archived rows in place (PostgreSQL). Only account
    erasure calls it; deleting archived rows stays impossible."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"SET LOCAL {ERASURE_FLAG} = 'yes'"))


def mark_archived(db) -> None:
    """Lets this transaction delete audit rows it has just archived (PostgreSQL)."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"SET LOCAL {ARCHIVED_FLAG} = 'yes'"))
