-- Least-privilege PostgreSQL roles for the application. Run once as a superuser (the local
-- `postgres` account) in an interactive psql session:
--
--   psql -U postgres -d postgres -f scripts/postgres/create_roles.sql
--
-- It creates the roles without passwords; set them right after, interactively, so they never
-- appear in a file or in shell history:
--
--   \password nba_owner
--   \password nba_app
--
-- nba_owner  owns the schema and runs migrations (alembic). Not used by the running app.
-- nba_app    what the web process and the worker connect as: read and write rows, use
--            sequences, nothing else (no DDL, no TRUNCATE, not a superuser, cannot create roles
--            or databases). The history triggers (app/core/history_guard.py) still apply to it.
--
-- Only the database nba_app_ai is changed. Other databases owned by nba_test (the disposable
-- test databases) are left alone.

CREATE ROLE nba_owner LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB;
CREATE ROLE nba_app   LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB;

ALTER DATABASE nba_app_ai OWNER TO nba_owner;

\connect nba_app_ai

ALTER SCHEMA public OWNER TO nba_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO nba_app;

-- Hand every table, sequence and function of this database's public schema to nba_owner.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO nba_owner', r.tablename);
    END LOOP;
    FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER SEQUENCE public.%I OWNER TO nba_owner', r.sequencename);
    END LOOP;
    FOR r IN SELECT p.oid::regprocedure AS fn FROM pg_proc p
             JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public' LOOP
        EXECUTE format('ALTER FUNCTION %s OWNER TO nba_owner', r.fn);
    END LOOP;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nba_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO nba_app;
-- Tables and sequences that later migrations (run as nba_owner) create get the same grants.
ALTER DEFAULT PRIVILEGES FOR ROLE nba_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO nba_app;
ALTER DEFAULT PRIVILEGES FOR ROLE nba_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO nba_app;
