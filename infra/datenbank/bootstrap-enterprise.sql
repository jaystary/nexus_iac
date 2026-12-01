-- Fourth logical database enterprise and its five least-privilege roles on the installation's RDS instance
-- (SPEC 4.11, 6.7, Issues #119, #174):
--   * enterprise_owner: owner of database enterprise, used solely by the schema-migrate Sync hook Job;
--     holds non-inherited SET (non-ADMIN) membership in siegel_eigner so schema-migrate can create and own
--     SECURITY DEFINER transaction-seal functions without RDS master credentials;
--   * enterprise_api: runtime role of the schema-pg-rds adapter pods (NOBYPASSRLS, zero DELETE/TRUNCATE grants, never owner);
--   * catalog_writer: catalog-sync hook role (NOBYPASSRLS, zero DELETE/TRUNCATE grants, never owner);
--   * outbox_worker: NOLOGIN NOBYPASSRLS NOINHERIT outbox-reader role (zero DELETE/TRUNCATE grants, never owner,
--     zero login password; forward-provisioned for role parity with the upstream adapter outbox role contract
--     so future RDS adoption of outbox_worker grants/policies works while enterprise_owner remains NOCREATEROLE,
--     keeping sensitive outbox payloads strictly non-loginable; unverified live against schema-pg-adapter until
--     the pinned adapter emits outbox_worker DDL);
--   * siegel_eigner: NOLOGIN owner role for SECURITY DEFINER transaction-seal functions (zero login password).
-- The Job datenbank-rollen of the release zentrale runs this script as the RDS master with psql against postgres,
-- keeping RDS master credentials strictly inside namespace zentrale (never in core or adapter-<name>).
-- Each \password reads its role's password twice from stdin (enterprise_owner, enterprise_api, catalog_writer):
-- psql hashes each password on the client, so no password stands in a statement, an argument or a server log.
-- Security invariants are verified BEFORE enabling LOGIN or rotating passwords so drifted ownership/grants
-- fail closed without activating login credentials.
-- Idempotent: a second run changes nothing except the salts of the three hashes.
\set ON_ERROR_STOP on

-- The RDS master (rds_superuser) is not a PostgreSQL superuser, so CREATE/ALTER ROLE cannot name
-- NOSUPERUSER or NOBYPASSRLS (PostgreSQL defaults every new role to both, and DO $verify$ below enforces
-- NOT rolsuper AND NOT rolbypassrls fail-closed on every run).
SELECT format('CREATE ROLE %I NOLOGIN NOCREATEDB NOCREATEROLE', r)
  FROM unnest(ARRAY['enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner']) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec
ALTER ROLE enterprise_owner NOCREATEDB NOCREATEROLE;
ALTER ROLE enterprise_api NOCREATEDB NOCREATEROLE;
ALTER ROLE catalog_writer NOCREATEDB NOCREATEROLE;
ALTER ROLE outbox_worker NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE NOINHERIT;
ALTER ROLE siegel_eigner NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE;
-- The RDS master is no superuser; it creates a database for a role only as a member of that role.
GRANT enterprise_owner TO CURRENT_USER;
-- Allow schema-migrate (enterprise_owner) to assign ownership of SECURITY DEFINER seal functions to siegel_eigner
-- without implicit privilege inheritance, without ADMIN OPTION, and without exposing RDS master credentials outside zentrale.
GRANT siegel_eigner TO enterprise_owner WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
-- Deterministically strip drifted role-to-role memberships.
REVOKE enterprise_owner FROM enterprise_api, catalog_writer, outbox_worker, siegel_eigner;
REVOKE siegel_eigner FROM enterprise_api, catalog_writer, outbox_worker;
REVOKE enterprise_api FROM catalog_writer, outbox_worker, siegel_eigner;
REVOKE catalog_writer FROM enterprise_api, outbox_worker, siegel_eigner;
REVOKE outbox_worker FROM enterprise_owner, enterprise_api, catalog_writer, siegel_eigner;

SELECT 'CREATE DATABASE enterprise OWNER enterprise_owner'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'enterprise') \gexec
REVOKE ALL ON DATABASE enterprise FROM PUBLIC;
REVOKE CONNECT ON DATABASE enterprise FROM outbox_worker, siegel_eigner;
GRANT CONNECT ON DATABASE enterprise TO enterprise_api, catalog_writer;

-- Revoke any drifted cross-database CONNECT privileges on sibling logical databases when present.
-- rule_store revokes enterprise roles on its own database in bootstrap-rule-store.sql (since fabrik_admin
-- revokes its temporary rule_store_owner membership immediately after creating rule_store).
SELECT format('REVOKE CONNECT ON DATABASE %I FROM enterprise_owner, enterprise_api, catalog_writer, outbox_worker, siegel_eigner', datname)
  FROM pg_database
  WHERE datname IN ('kern', 'keycloak', 'forgejo') \gexec

-- Switch into database enterprise, lock search_path and public schema CREATE before installing btree_gist
-- (for bitemporal GiST exclusions) as the RDS master (rds_superuser).
\connect enterprise
SET search_path = pg_catalog, public;
REVOKE CREATE ON SCHEMA public FROM PUBLIC, enterprise_api, catalog_writer, outbox_worker, siegel_eigner;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;

-- Pre-login fail-closed audit: reject any privilege, ownership, membership, default-ACL, extension, or table-grant
-- drift BEFORE writing passwords or enabling LOGIN on enterprise_owner, enterprise_api, and catalog_writer.
DO $verify$
BEGIN
    IF current_database() <> 'enterprise'
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer')
             AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls) <> 3
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'outbox_worker'
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb
             AND NOT rolbypassrls AND NOT rolinherit) <> 1
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'siegel_eigner'
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls) <> 1
       OR (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'enterprise' AND r.rolname = 'enterprise_owner') <> 1
       OR EXISTS (SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'enterprise' AND r.rolname IN ('enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner'))
       OR NOT pg_has_role('enterprise_owner', 'siegel_eigner', 'SET')
       OR pg_has_role('enterprise_owner', 'siegel_eigner', 'USAGE')
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE r.rolname = 'siegel_eigner' AND mem.rolname = 'enterprise_owner' AND m.admin_option
       )
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname IN ('enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner')
       )
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname = 'enterprise_owner' AND r.rolname <> 'siegel_eigner'
       )
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE r.rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner')
             AND mem.rolname <> CURRENT_USER
             AND NOT (r.rolname = 'siegel_eigner' AND mem.rolname = 'enterprise_owner')
       )
       OR EXISTS (
           SELECT 1
           FROM pg_roles u
           CROSS JOIN unnest(ARRAY['enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner']) AS target(rolname)
           WHERE NOT u.rolsuper
             AND u.rolname <> CURRENT_USER
             AND u.rolname <> target.rolname
             AND NOT (target.rolname = 'siegel_eigner' AND u.rolname = 'enterprise_owner')
             AND (
                 pg_has_role(u.oid, target.rolname, 'USAGE')
                 OR pg_has_role(u.oid, target.rolname, 'SET')
             )
       )
       OR has_database_privilege('public', 'enterprise', 'CONNECT')
       OR has_database_privilege('outbox_worker', 'enterprise', 'CONNECT')
       OR has_database_privilege('siegel_eigner', 'enterprise', 'CONNECT')
       OR EXISTS (
           SELECT 1
           FROM pg_database d
           CROSS JOIN unnest(ARRAY['enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner']) AS r(rolname)
           WHERE d.datname IN ('kern', 'keycloak', 'forgejo', 'rule_store')
             AND has_database_privilege(r.rolname, d.datname, 'CONNECT')
       )
       OR has_schema_privilege('public', 'public', 'CREATE')
       OR has_schema_privilege('enterprise_api', 'public', 'CREATE')
       OR has_schema_privilege('catalog_writer', 'public', 'CREATE')
       OR has_schema_privilege('outbox_worker', 'public', 'CREATE')
       OR has_schema_privilege('siegel_eigner', 'public', 'CREATE')
       OR NOT EXISTS (
           SELECT 1
           FROM pg_extension e
           JOIN pg_namespace n ON n.oid = e.extnamespace
           WHERE e.extname = 'btree_gist' AND n.nspname = 'public'
       )
       OR EXISTS (
           SELECT 1
           FROM pg_default_acl d
           CROSS JOIN LATERAL aclexplode(d.defaclacl) AS a
           LEFT JOIN pg_roles g ON g.oid = a.grantee
           WHERE d.defaclobjtype = 'r'
             AND a.privilege_type IN ('DELETE', 'TRUNCATE')
             AND (a.grantee = 0 OR g.rolname IN ('enterprise_api', 'catalog_writer', 'outbox_worker'))
       )
       OR EXISTS (
           SELECT 1
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN unnest(ARRAY['enterprise_api', 'catalog_writer', 'outbox_worker']) AS r(rolname)
           WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
             AND n.nspname NOT IN ('pg_catalog', 'information_schema')
             AND (
                 has_table_privilege(r.rolname, c.oid, 'DELETE')
                 OR has_table_privilege(r.rolname, c.oid, 'TRUNCATE')
             )
       ) THEN
        RAISE EXCEPTION 'datenbank enterprise bootstrap: roles, extension, database, or grants are not as declared';
    END IF;
END
$verify$;

-- Only after all ownership, extension, membership, and privilege checks pass: hash passwords client-side and enable LOGIN.
\password enterprise_owner
\password enterprise_api
\password catalog_writer
ALTER ROLE enterprise_owner LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE enterprise_api LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE catalog_writer LOGIN NOCREATEDB NOCREATEROLE;
ALTER ROLE outbox_worker NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE NOINHERIT;
ALTER ROLE siegel_eigner NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE;

DO $verify_logins$
BEGIN
    IF (SELECT count(*) FROM pg_roles
        WHERE rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer')
          AND rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls) <> 3
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'outbox_worker'
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb
             AND NOT rolbypassrls AND NOT rolinherit) <> 1
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'siegel_eigner'
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolbypassrls) <> 1 THEN
        RAISE EXCEPTION 'datenbank enterprise bootstrap: post-login role attributes are not as declared';
    END IF;
END
$verify_logins$;
