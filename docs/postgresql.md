# PostgreSQL: setup, migration, operations

PostgreSQL is the authoritative database for any shared or hosted run. The SQLite files under
`data/` remain for local development and tests; outside a local run (`NBA_ENVIRONMENT` other
than `local`) the application refuses to start on anything but PostgreSQL.

## Configuration

| Setting | Meaning |
|---|---|
| `NBA_DATABASE_URL` | `postgresql+psycopg://USER@HOST:5432/DB` (add `?sslmode=require` or `verify-full` for a managed server). Leave the password out and let libpq read it from a pgpass file or `PGPASSWORD`; never commit it. |
| `NBA_DATABASE_PROFILE` | `ai` or `traditional`: which of the two databases this URL is. It labels the database and protects a traditional one from migrations. |
| `NBA_DB_POOL_SIZE`, `NBA_DB_MAX_OVERFLOW` | Connections per process (10 + 10 by default). Request threads per process are limited to the same number. Size them so `processes x (pool + overflow)` stays below the server's `max_connections` (4 processes x 20 = 80 of PostgreSQL's default 100). |
| `NBA_DB_POOL_TIMEOUT_SECONDS`, `NBA_DB_POOL_RECYCLE_SECONDS` | Wait for a free connection (10 s; then the request is answered 503 with `Retry-After`, counted in `nba_db_pool_timeouts_total`); recycle connections (30 min). Connections are checked before use (`pool_pre_ping`). |
| `NBA_DB_STATEMENT_TIMEOUT_MS` | Optional server-side statement timeout (0 = none). |

Every session runs in UTC (`-c timezone=UTC`): stored instants are naive UTC (Master_Build rule
65), so database defaults and date functions agree with the application whatever the server's
own time zone is.

Nothing in the application assumes `localhost`, a file path or a particular server: moving to a
managed PostgreSQL is a change of `NBA_DATABASE_URL` (and TLS mode), plus the provider-specific
checks listed at the end. That move has not been verified yet.

## Roles

Use two roles (`scripts/postgres/create_roles.sql`, run once by a superuser; it creates them without passwords, set them with `\password` in the same psql session):

- `nba_owner` owns the schema and runs migrations.
- `nba_app` is what the web process and the worker use: row access and sequences only.

The local installation currently runs the application as `nba_test`, a non-superuser role with
`CREATEDB` that owns the application databases. It cannot create other roles, so the split
above needs a superuser (see "Open items").

## Migrations

Migrations run as a separate step, never at application start-up:

```
alembic upgrade head                 # uses NBA_DATABASE_URL
alembic -x url=postgresql+psycopg://nba_owner@host/db -x profile=ai upgrade head
```

- On PostgreSQL a session-level advisory lock serialises migrations, so two replicas or a deploy
  job and an operator never migrate at the same time.
- A database labelled `traditional` (by `NBA_DATABASE_PROFILE` or `-x profile=traditional`) is
  refused unless `-x allow_traditional=yes` is given, exactly like the traditional SQLite file.
- Batch (table rebuild) mode is used on SQLite only; PostgreSQL gets plain `ALTER` statements.
- The whole chain runs up, checks, down and up again on PostgreSQL in
  `tests/test_migrations_postgres.py` and in CI.
- `alembic stamp` is never a way to hide a schema difference: compare first.

## Moving data from SQLite (what was done locally on 2026-10-25)

1. Back up each source with the SQLite online backup API and prove the copy:
   `python -m app.backup create FILE` and `python -m app.backup verify FILE`.
2. Work on a copy of the backup, never on the live file. Bring the copy to the target revision:
   `alembic -x url=sqlite:///COPY upgrade head`.
3. Create the target database and migrate it to the same revision.
4. Copy and prove: `python -m app.dbcopy SOURCE_URL TARGET_URL --report report.json`. The tool
   refuses a target that is not empty or not at the same revision, copies every model table,
   moves sequences past the highest id, then compares primary keys and a SHA-256 of every row's
   content table by table. The report is machine-checkable (`all_match`).
5. Point the application at the new database (`NBA_DATABASE_URL`, with the profile), start it,
   check `/api/ready`, sign in as each role.
6. Keep the SQLite files untouched until the move is accepted; they are the rollback. Writes made
   after cut-over exist only in PostgreSQL.

## Backups

- `python -m app.backup create` runs `pg_dump --format=custom` of the configured database.
- `python -m app.backup verify FILE --into postgresql+psycopg://user@host/empty_scratch_db`
  restores it into a separate empty database (never the application database) and counts rows.
- A demo rebuild (Admin > Reset, local demo only) takes a backup first and refuses to run if it
  fails.

## History protection

On PostgreSQL, triggers make `history_archive` append-only and refuse `TRUNCATE` of `audit_log`
and deletion of audit rows that were not archived in the same transaction
(`app/core/history_guard.py`). They apply to every role that is not a superuser bypassing
triggers.

## Health

- `GET /api/health`: liveness, touches nothing.
- `GET /api/ready`: 200 only when the database answers and its schema is at the revision this
  code expects; 503 otherwise. It reports states, never URLs, hosts or error text.

## Open items

- Create `nba_owner` / `nba_app` (superuser needed) and switch the application to `nba_app`.
- The local server listens on all interfaces (`listen_addresses = '*'`). `pg_hba.conf` accepts
  only loopback clients, so remote clients are refused at authentication, but the port is open on
  the network. To close it: set `listen_addresses = 'localhost'` in
  `C:\Program Files\PostgreSQL\18\data\postgresql.conf` and restart the `postgresql-x64-18`
  service (administrator).
- Managed PostgreSQL (future): verify TLS (`sslmode=verify-full` with the provider's CA), the
  provider's connection limits against the pool settings, backups and point-in-time restore,
  and that triggers and advisory locks behave the same there.
