-- Roles and databases on the Zentrale database (spec 10 "Zentrale-Datenbank"): Temporal and the Event Log.
-- Root runs it as the RDS master with psql against the database postgres, until the PostgreSQL provider takes it over (spec 51).
-- Pass -v factory_db=factory_<factory>_context for a Factory other than pilot; unset defaults to factory_pilot_context.
-- New roles are NOLOGIN: the task that switches Temporal or the Event Log writers over sets LOGIN and the password with its Secret.
-- Idempotent: a second run changes nothing, also after that switch.
\set ON_ERROR_STOP on
\if :{?factory_db}
\else
\set factory_db factory_pilot_context
\endif

-- Fail closed before any DDL or \connect if factory_db is empty or outside the canonical factory_<name>_context form.
SELECT set_config('fabrik.factory_db', :'factory_db', false);
DO $validate$
DECLARE
    target_db text := current_setting('fabrik.factory_db');
BEGIN
    IF target_db !~ '^factory_[a-z]([a-z0-9_-]{0,28}[a-z0-9])?_context$' THEN
        RAISE EXCEPTION 'zentrale bootstrap: invalid factory_db %', target_db;
    END IF;
END
$validate$;

SELECT format('CREATE ROLE %I NOLOGIN', r) FROM unnest(ARRAY['temporal', 'context_owner', 'context_writer', 'context_reader', 'sicherung']) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec
-- The RDS master is no superuser; it may own objects of a role and create its databases only as a member of that role.
GRANT temporal, context_owner TO CURRENT_USER;

SELECT 'CREATE DATABASE temporal OWNER temporal' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'temporal') \gexec
SELECT 'CREATE DATABASE temporal_visibility OWNER temporal' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'temporal_visibility') \gexec
SELECT format('CREATE DATABASE %I OWNER context_owner', :'factory_db')
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'factory_db') \gexec
SELECT format('REVOKE ALL ON DATABASE temporal, temporal_visibility, %I FROM PUBLIC', :'factory_db') \gexec

-- Temporal's PostgreSQL visibility schema needs btree_gin; created here so its schema job needs no extension rights.
\connect temporal_visibility
CREATE EXTENSION IF NOT EXISTS btree_gin;
-- infra/context/database/schema.sql expects vector in the Event Log database (spec 10, step 1 of the move).
\connect :factory_db
CREATE EXTENSION IF NOT EXISTS vector;

SELECT set_config('fabrik.factory_db', :'factory_db', false);
DO $verify$
DECLARE
    target_db text := current_setting('fabrik.factory_db');
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('temporal', 'context_owner', 'context_writer', 'context_reader', 'sicherung')
          AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb) <> 5
       OR (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE (d.datname, r.rolname) IN (('temporal', 'temporal'), ('temporal_visibility', 'temporal'), (target_db, 'context_owner'))) <> 3
       OR current_database() <> target_db THEN
        RAISE EXCEPTION 'zentrale bootstrap: roles or database owners are not as specified';
    END IF;
END
$verify$;
SELECT 'bootstrap ok|' || string_agg(extname || ' ' || extversion, ',' ORDER BY extname) FROM pg_extension WHERE extname IN ('vector');
