-- The official image runs this only on a NEW/EMPTY database volume.
-- This non-superuser development owner is not the final service-role model.
-- No URL tables or behavioral schema are created in Stage 0.
-- A .sql hook is read by psql instead of executing a host-mounted script.
\set ON_ERROR_STOP on
\set ECHO none
\getenv app_user APP_DB_USER
\getenv app_db POSTGRES_DB
\set app_password `test -s /run/secrets/pg_app_password && cat /run/secrets/pg_app_password`

-- ON_ERROR_STOP turns this constant SQL error into a failed initialization.
-- Never create a passwordless role if reading the secret failed or was empty.
\if :SHELL_ERROR
DO $bootstrap_error$
BEGIN
    RAISE EXCEPTION 'Cannot read a nonempty development password secret';
END;
$bootstrap_error$;
\endif

-- A repeated manual recovery must not reset an existing account's password.
SELECT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = :'app_user'
) AS app_role_exists \gset
\if :app_role_exists
DO $bootstrap_error$
BEGIN
    RAISE EXCEPTION 'Development role already exists; nothing changed';
END;
$bootstrap_error$;
\endif

BEGIN;
-- Keep credential-bearing SQL out of statement and failed-statement logs.
SET LOCAL log_statement = none;
SET LOCAL log_min_error_statement = panic;
CREATE ROLE :"app_user" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    PASSWORD :'app_password';
ALTER DATABASE :"app_db" OWNER TO :"app_user";
COMMIT;
\unset app_password
