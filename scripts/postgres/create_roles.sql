-- Least-privilege PostgreSQL roles for the application. Run once as a superuser (for example
-- the local `postgres` account), from psql, after creating the databases:
--
--   psql -U postgres -v owner_password="'...'" -v app_password="'...'" -f scripts/postgres/create_roles.sql
--
-- Passwords are passed on the command line here only as psql variables; keep them out of shell
-- history (or set them afterwards with \password). Never commit them.
--
-- nba_owner  owns the schema and runs migrations (alembic). Not used by the running app.
-- nba_app    what the web process and the worker connect as: read and write rows, use
--            sequences, nothing else (no DDL, no TRUNCATE, no superuser, cannot create roles or
--            databases). The history triggers (app/core/history_guard.py) still apply to it.

CREATE ROLE nba_owner LOGIN PASSWORD :owner_password NOSUPERUSER NOCREATEROLE NOCREATEDB;
CREATE ROLE nba_app   LOGIN PASSWORD :app_password   NOSUPERUSER NOCREATEROLE NOCREATEDB;

-- For each application database (nba_app_ai, and nba_app_traditional if kept):
\connect nba_app_ai
ALTER DATABASE nba_app_ai OWNER TO nba_owner;
ALTER SCHEMA public OWNER TO nba_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO nba_app;
REASSIGN OWNED BY CURRENT_USER TO nba_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nba_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO nba_app;
-- Tables and sequences the owner creates later (new migrations) get the same grants.
ALTER DEFAULT PRIVILEGES FOR ROLE nba_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nba_app;
ALTER DEFAULT PRIVILEGES FOR ROLE nba_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO nba_app;
