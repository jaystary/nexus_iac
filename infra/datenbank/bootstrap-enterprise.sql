-- Fourth logical database enterprise and its four least-privilege roles on the installation's RDS instance
-- (SPEC 4.11, 6.7, Issue #119):
--   * enterprise_owner: owner of database enterprise, used solely by the pre-upgrade schema-migrate hook Job;
--     holds non-inherited SET membership in siegel_eigner so schema-migrate can transfer ownership of SECURITY DEFINER
--     transaction-seal functions without RDS master credentials;
--   * enterprise_api: runtime role of the schema-pg-rds adapter pods (NOBYPASSRLS, zero DELETE grants, never owner);
--   * catalog_writer: pre-upgrade catalog-sync hook role (NOBYPASSRLS, zero DELETE grants, never owner);
--   * siegel_eigner: NOLOGIN owner role for SECURITY DEFINER transaction-seal functions (zero login password).
-- The Job datenbank-rollen of the release zentrale runs this script as the RDS master with psql against postgres,
-- keeping RDS master credentials strictly inside namespace zentrale (never in core or adapter-<name>).
-- Each \password reads its role's password twice from stdin (enterprise_owner, enterprise_api, catalog_writer):
-- psql hashes each password on the client, so no password stands in a statement, an argument or a server log.
-- Idempotent: a second run changes nothing except the salts of the three hashes.
\set ON_ERROR_STOP on

-- The RDS master (rds_superuser) is not a PostgreSQL superuser, so CREATE/ALTER ROLE cannot name
-- NOSUPERUSER or NOBYPASSRLS (PostgreSQL defaults every new role to both, and DO $verify$ below enforces
-- NOT rolsuper AND NOT rolbypassrls fail-closed on every run).
SELECT format('CREATE ROLE %I NOLOGIN NOCREATEDB NOCREATEROLE', r)
  FROM unnest(ARRAY['enterprise_owner', 'enterprise_api', 'catalog_writer', 'siegel_eigner']) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec
\password enterprise_owner
\password enterprise_api
\password catalog_writer
ALTER ROLE enterprise_owner LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE enterprise_api LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE catalog_writer LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE siegel_eigner NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE;
-- The RDS master is no superuser; it creates a database for a role only as a member of that role.
GRANT enterprise_owner TO CURRENT_USER;
-- Allow schema-migrate (enterprise_owner) to assign ownership of SECURITY DEFINER seal functions to siegel_eigner
-- without implicit privilege inheritance and without exposing RDS master credentials outside zentrale.
GRANT siegel_eigner TO enterprise_owner WITH INHERIT FALSE, SET TRUE;

SELECT 'CREATE DATABASE enterprise OWNER enterprise_owner'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'enterprise') \gexec
REVOKE ALL ON DATABASE enterprise FROM PUBLIC;
GRANT CONNECT ON DATABASE enterprise TO enterprise_api, catalog_writer;

-- Switch into database enterprise so privileged extension installation (btree_gist for bitemporal GiST exclusions)
-- and schema hardening execute inside enterprise as the RDS master (rds_superuser).
\connect enterprise
CREATE EXTENSION IF NOT EXISTS btree_gist;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

DO $verify$
BEGIN
    IF current_database() <> 'enterprise'
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer')
             AND rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls) <> 3
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'siegel_eigner'
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls) <> 1
       OR (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'enterprise' AND r.rolname = 'enterprise_owner') <> 1
       OR EXISTS (SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'enterprise' AND r.rolname IN ('enterprise_api', 'catalog_writer', 'siegel_eigner'))
       OR pg_has_role('enterprise_api', 'enterprise_owner', 'MEMBER')
       OR pg_has_role('enterprise_api', 'siegel_eigner', 'MEMBER')
       OR pg_has_role('catalog_writer', 'enterprise_owner', 'MEMBER')
       OR pg_has_role('catalog_writer', 'siegel_eigner', 'MEMBER')
       OR NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'btree_gist')
       OR EXISTS (
           SELECT 1
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN unnest(ARRAY['enterprise_api', 'catalog_writer']) AS r(rolname)
           WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
             AND n.nspname NOT IN ('pg_catalog', 'information_schema')
             AND has_table_privilege(r.rolname, c.oid, 'DELETE')
       ) THEN
        RAISE EXCEPTION 'datenbank enterprise bootstrap: roles, extension, database, or grants are not as declared';
    END IF;
END
$verify$;
