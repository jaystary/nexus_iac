-- Database and separate roles of the kernel on the installation's RDS instance (SPEC 4.11, 6.7, Issue #13):
--   * kern_owner: owner of database kern, used solely by the kernel migration Job (secrets.migration);
--   * kern_node: runtime role of the kernel node pods (secrets.database, migration.role), granted least-privilege
--     rights by `kernel-node migrate` (`roles.sql`) and never the owner of kern.
-- The Job datenbank-rollen of the release zentrale runs this script as the RDS master with psql against postgres.
-- Each \password reads its role's password twice from stdin (kern_owner first, then kern_node): psql hashes it on
-- the client, so no password stands in a statement, an argument or a server log.
-- Idempotent: a second run changes nothing but the salt of the two hashes.
\set ON_ERROR_STOP on

SELECT format('CREATE ROLE %I NOLOGIN', r) FROM unnest(ARRAY['kern_owner', 'kern_node']) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec
\password kern_owner
\password kern_node
ALTER ROLE kern_owner LOGIN;
ALTER ROLE kern_node LOGIN;
-- The RDS master is no superuser; it creates a database for a role only as a member of that role.
GRANT kern_owner TO CURRENT_USER;

SELECT 'CREATE DATABASE kern OWNER kern_owner'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'kern') \gexec
REVOKE ALL ON DATABASE kern FROM PUBLIC;
GRANT CONNECT ON DATABASE kern TO kern_node;

DO $verify$
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('kern_owner', 'kern_node')
          AND rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb) <> 2
       OR (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'kern' AND r.rolname = 'kern_owner') <> 1
       OR EXISTS (SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'kern' AND r.rolname = 'kern_node') THEN
        RAISE EXCEPTION 'datenbank kern bootstrap: roles or database are not as declared';
    END IF;
END
$verify$;
