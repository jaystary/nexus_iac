-- Databases and owner roles of the Zentrale on the installation's RDS instance (SPEC 6.7): keycloak and forgejo.
-- The Job datenbank-rollen of the release zentrale runs it as the RDS master with psql against the database postgres.
-- Each \password reads its role's password twice from stdin, in the order below (keycloak, forgejo): psql hashes it on the
-- client, so no password stands in a statement, an argument or a server log.
-- Idempotent: a second run changes nothing but the salt of the two hashes.
\set ON_ERROR_STOP on

SELECT format('CREATE ROLE %I NOLOGIN', r) FROM unnest(ARRAY['keycloak', 'forgejo']) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec
\password keycloak
\password forgejo
ALTER ROLE keycloak LOGIN;
ALTER ROLE forgejo LOGIN;
-- The RDS master is no superuser; it creates a database for a role only as a member of that role.
GRANT keycloak, forgejo TO CURRENT_USER;

SELECT format('CREATE DATABASE %I OWNER %I', r, r) FROM unnest(ARRAY['keycloak', 'forgejo']) r
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = r) \gexec
REVOKE ALL ON DATABASE keycloak, forgejo FROM PUBLIC;

DO $verify$
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('keycloak', 'forgejo')
          AND rolcanlogin AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb) <> 2
       OR (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE (d.datname, r.rolname) IN (('keycloak', 'keycloak'), ('forgejo', 'forgejo'))) <> 2 THEN
        RAISE EXCEPTION 'datenbank bootstrap: roles or databases are not as declared';
    END IF;
END
$verify$;
