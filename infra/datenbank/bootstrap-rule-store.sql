-- Unified fifth logical database rule_store hosting BOTH Slice 1 (rule_store, siegel, siegel_meta) and Track 6
-- (rule_store_t6, vertrag, siegel_t6, siegel_meta_t6) with strictly non-colliding cluster-wide PostgreSQL roles
-- on the installation's shared RDS PostgreSQL 18 instance (SPEC 6.7, Issue #137):
--
-- Cluster-wide role non-collision with bootstrap-enterprise.sql (which owns LOGIN enterprise_owner and NOLOGIN
-- siegel_eigner for database enterprise):
--   * Slice 1 NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT managed roles (6; SchemaConfig(seal_owner_role="siegel_rs_eigner")):
--       owners:   rule_store_owner, siegel_rs_eigner
--       runtimes: rule_store_writer, rule_store_reader, idp_membership_sync, declass_registrar
--   * Track 6 NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT managed roles (12; TemplateSchemaConfig with
--     enterprise_owner_role="vertrag_owner", enterprise_writer_role="vertrag_writer", enterprise_reader_role="vertrag_reader"):
--       owners:   rule_store_t6_owner, siegel_t6_eigner, vertrag_owner
--       runtimes: rule_store_t6_writer, rule_store_t6_reader, declass_t6_registrar,
--                 vertrag_writer, vertrag_reader, receipt_registrar, cohort_publisher,
--                 gate_batch_prover, audit_verifikator
--   * 1:1 disjoint LOGIN NOCREATEDB NOCREATEROLE NOINHERIT runtime login roles (13), each holding strictly
--     WITH INHERIT FALSE, SET TRUE, ADMIN FALSE on its single target runtime role:
--       rs_writer_login         -> rule_store_writer
--       rs_reader_login         -> rule_store_reader
--       rs_idp_sync_login       -> idp_membership_sync
--       rs_declass_login        -> declass_registrar
--       t6_rs_writer_login      -> rule_store_t6_writer
--       t6_rs_reader_login      -> rule_store_t6_reader
--       t6_declass_login        -> declass_t6_registrar
--       vertrag_writer_login    -> vertrag_writer
--       vertrag_reader_login    -> vertrag_reader
--       receipt_registrar_login -> receipt_registrar
--       cohort_publisher_login  -> cohort_publisher
--       gate_batch_prover_login -> gate_batch_prover
--       audit_verifikator_login -> audit_verifikator
--   * Dedicated DDL applier role rule_store_migrator (LOGIN CREATEDB CREATEROLE NOINHERIT):
--       holds WITH INHERIT FALSE, SET FALSE, ADMIN TRUE solely on the 18 managed NOLOGIN roles (zero standing
--       SET/INHERIT membership in any owner role, zero access to enterprise/kern/keycloak/forgejo), allowing
--       rule-store Sync hook Jobs to apply Slice 1 and Track 6 DDL atomically without RDS master credentials
--       (PG16+/PG18 requires CREATEDB alongside CREATEROLE to execute ALTER ROLE ... NOCREATEDB).
--   * Dedicated least-privilege catalog audit login role rule_store_auditor (LOGIN NOCREATEDB NOCREATEROLE NOINHERIT):
--       holds ZERO role memberships and ONLY CONNECT ON DATABASE rule_store for wave-3 read-only catalog auditing.
--
-- Runs as RDS master (rds_superuser) inside namespace zentrale's datenbank-rollen Job.
-- Each \password reads its role's password twice from stdin in the exact deterministic order listed below:
-- psql hashes every password client-side so zero plaintext passwords appear in SQL statements, arguments, or server logs.
-- On initial bootstrap, security invariants are verified BEFORE enabling LOGIN or writing passwords; on re-runs,
-- existing login roles remain LOGIN while invariants are re-verified and steady-state memberships stay intact without churn.
\set ON_ERROR_STOP on

-- 1. Provision all 18 managed NOLOGIN roles (RDS-safe: never name NOSUPERUSER or NOBYPASSRLS directly).
SELECT format('CREATE ROLE %I NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT', r)
  FROM unnest(ARRAY[
    'rule_store_owner', 'siegel_rs_eigner',
    'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
    'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
    'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
    'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
    'cohort_publisher', 'gate_batch_prover', 'audit_verifikator'
  ]) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec

SELECT format('ALTER ROLE %I NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE NOINHERIT', r)
  FROM unnest(ARRAY[
    'rule_store_owner', 'siegel_rs_eigner',
    'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
    'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
    'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
    'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
    'cohort_publisher', 'gate_batch_prover', 'audit_verifikator'
  ]) r \gexec

-- 2. Provision all 13 disjoint runtime login roles, rule_store_auditor, and rule_store_migrator (created NOLOGIN until $verify$ passes).
SELECT format('CREATE ROLE %I NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT', r)
  FROM unnest(ARRAY[
    'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
    't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
    'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
    'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login',
    'rule_store_auditor'
  ]) r
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec

SELECT format('ALTER ROLE %I NOCREATEDB NOCREATEROLE NOINHERIT', r)
  FROM unnest(ARRAY[
    'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
    't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
    'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
    'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login',
    'rule_store_auditor'
  ]) r \gexec

SELECT 'CREATE ROLE rule_store_migrator NOLOGIN CREATEDB CREATEROLE NOINHERIT'
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rule_store_migrator') \gexec
ALTER ROLE rule_store_migrator CREATEDB CREATEROLE NOINHERIT;

-- 3. Create logical database rule_store owned by rule_store_owner using strictly temporary non-superuser bootstrap
--    membership that is revoked immediately afterwards so ZERO login roles hold standing active owner membership.
DO $db_owner_grant$
BEGIN
    IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = CURRENT_USER) THEN
        EXECUTE format('GRANT %I TO %I WITH INHERIT TRUE, SET TRUE, ADMIN FALSE', 'rule_store_owner', CURRENT_USER);
    END IF;
END
$db_owner_grant$;

SELECT 'CREATE DATABASE rule_store OWNER rule_store_owner'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'rule_store') \gexec

-- 4. Deterministically strip ONLY drifted role-to-role memberships across all 33 rule_store roles (skipping exact
--    desired steady-state rows so live runtime SET ROLE never glitches on re-runs, and using GRANTED BY ... CASCADE
--    on real drift so migrator-granted or third-party-granted drift is repaired cleanly), then ensure exact grants.
DO $strip_drift$
DECLARE
    rec RECORD;
    rs_roles text[] := ARRAY[
        'rule_store_owner', 'siegel_rs_eigner',
        'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
        'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
        'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
        'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
        'cohort_publisher', 'gate_batch_prover', 'audit_verifikator',
        'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
        't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
        'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
        'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login',
        'rule_store_migrator', 'rule_store_auditor'
    ];
    managed_nologin text[] := ARRAY[
        'rule_store_owner', 'siegel_rs_eigner',
        'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
        'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
        'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
        'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
        'cohort_publisher', 'gate_batch_prover', 'audit_verifikator'
    ];
BEGIN
    -- Revoke ONLY drifted memberships (non-desired edges, wrong options, or non-CURRENT_USER grantor),
    -- ordering non-CURRENT_USER grantors first so dependent privileges are removed cleanly before parent edges.
    FOR rec IN
        SELECT r.rolname AS role_name, mem.rolname AS member_name, g.rolname AS grantor_name
        FROM pg_catalog.pg_auth_members m
        JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
        JOIN pg_catalog.pg_roles mem ON mem.oid = m.member
        JOIN pg_catalog.pg_roles g ON g.oid = m.grantor
        WHERE (r.rolname = ANY (rs_roles) OR mem.rolname = ANY (rs_roles) OR g.rolname = 'rule_store_migrator')
          AND NOT (
              mem.rolname = CURRENT_USER AND (
                  (m.admin_option AND NOT m.inherit_option AND NOT m.set_option)
                  OR r.rolname = 'rule_store_owner'
              )
          )
          AND NOT (
              mem.rolname = 'rule_store_migrator'
              AND r.rolname = ANY (managed_nologin)
              AND NOT m.inherit_option AND NOT m.set_option AND m.admin_option
              AND g.rolname = CURRENT_USER
          )
          AND NOT (
              NOT m.inherit_option AND m.set_option AND NOT m.admin_option
              AND g.rolname = CURRENT_USER
              AND (mem.rolname, r.rolname) IN (
                  ('rs_writer_login',         'rule_store_writer'),
                  ('rs_reader_login',         'rule_store_reader'),
                  ('rs_idp_sync_login',       'idp_membership_sync'),
                  ('rs_declass_login',        'declass_registrar'),
                  ('t6_rs_writer_login',      'rule_store_t6_writer'),
                  ('t6_rs_reader_login',      'rule_store_t6_reader'),
                  ('t6_declass_login',        'declass_t6_registrar'),
                  ('vertrag_writer_login',    'vertrag_writer'),
                  ('vertrag_reader_login',    'vertrag_reader'),
                  ('receipt_registrar_login', 'receipt_registrar'),
                  ('cohort_publisher_login',  'cohort_publisher'),
                  ('gate_batch_prover_login', 'gate_batch_prover'),
                  ('audit_verifikator_login', 'audit_verifikator')
              )
          )
        ORDER BY (g.rolname = CURRENT_USER) ASC, r.rolname, mem.rolname, g.rolname
    LOOP
        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_auth_members m
            JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
            JOIN pg_catalog.pg_roles mem ON mem.oid = m.member
            JOIN pg_catalog.pg_roles g ON g.oid = m.grantor
            WHERE r.rolname = rec.role_name
              AND mem.rolname = rec.member_name
              AND g.rolname = rec.grantor_name
        ) THEN
            IF rec.grantor_name <> CURRENT_USER AND NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = CURRENT_USER) THEN
                IF EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_auth_members m2
                    JOIN pg_catalog.pg_roles r2 ON r2.oid = m2.roleid
                    JOIN pg_catalog.pg_roles mem2 ON mem2.oid = m2.member
                    WHERE r2.rolname = rec.grantor_name
                      AND mem2.rolname = CURRENT_USER
                      AND m2.admin_option
                ) THEN
                    EXECUTE format('GRANT %I TO %I WITH INHERIT TRUE, SET FALSE, ADMIN FALSE', rec.grantor_name, CURRENT_USER);
                    EXECUTE format('REVOKE %I FROM %I GRANTED BY %I CASCADE', rec.role_name, rec.member_name, rec.grantor_name);
                    EXECUTE format('REVOKE %I FROM %I GRANTED BY %I', rec.grantor_name, CURRENT_USER, CURRENT_USER);
                END IF;
            ELSE
                EXECUTE format('REVOKE %I FROM %I GRANTED BY %I CASCADE', rec.role_name, rec.member_name, rec.grantor_name);
            END IF;
        END IF;
    END LOOP;

    -- Strip any drifted active SET/INHERIT membership on the other 4 owner roles from CURRENT_USER.
    FOR rec IN
        SELECT unnest(ARRAY['siegel_rs_eigner', 'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner']) AS owner_name
    LOOP
        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_auth_members m
            JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
            JOIN pg_catalog.pg_roles mem ON mem.oid = m.member
            WHERE r.rolname = rec.owner_name
              AND mem.rolname = CURRENT_USER
              AND (m.inherit_option OR m.set_option)
        ) THEN
            EXECUTE format('REVOKE INHERIT OPTION FOR %I FROM %I', rec.owner_name, CURRENT_USER);
            EXECUTE format('REVOKE SET OPTION FOR %I FROM %I', rec.owner_name, CURRENT_USER);
        END IF;
    END LOOP;

    -- Ensure exact ADMIN-only (INHERIT FALSE, SET FALSE, ADMIN TRUE) on the 18 managed roles for rule_store_migrator.
    FOR rec IN SELECT unnest(managed_nologin) AS target_role LOOP
        EXECUTE format('GRANT %I TO rule_store_migrator WITH INHERIT FALSE, SET FALSE, ADMIN TRUE', rec.target_role);
    END LOOP;
END
$strip_drift$;

-- Exact 1:1 disjoint runtime grants (INHERIT FALSE, SET TRUE, ADMIN FALSE).
GRANT rule_store_writer    TO rs_writer_login         WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT rule_store_reader    TO rs_reader_login         WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT idp_membership_sync  TO rs_idp_sync_login       WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT declass_registrar    TO rs_declass_login        WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT rule_store_t6_writer TO t6_rs_writer_login      WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT rule_store_t6_reader TO t6_rs_reader_login      WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT declass_t6_registrar TO t6_declass_login        WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT vertrag_writer       TO vertrag_writer_login    WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT vertrag_reader       TO vertrag_reader_login    WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT receipt_registrar    TO receipt_registrar_login WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT cohort_publisher     TO cohort_publisher_login  WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT gate_batch_prover    TO gate_batch_prover_login WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;
GRANT audit_verifikator    TO audit_verifikator_login WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;

-- 5. Database CONNECT and cross-database isolation.
REVOKE ALL ON DATABASE rule_store FROM PUBLIC;
GRANT CONNECT ON DATABASE rule_store TO
    rs_writer_login, rs_reader_login, rs_idp_sync_login, rs_declass_login,
    t6_rs_writer_login, t6_rs_reader_login, t6_declass_login,
    vertrag_writer_login, vertrag_reader_login, receipt_registrar_login,
    cohort_publisher_login, gate_batch_prover_login, audit_verifikator_login,
    rule_store_auditor;
GRANT CONNECT, CREATE ON DATABASE rule_store TO rule_store_migrator;

-- Revoke any drifted cross-database CONNECT privileges on sibling logical databases when present.
SELECT format(
    'REVOKE CONNECT ON DATABASE %I FROM '
    'rule_store_owner, siegel_rs_eigner, rule_store_writer, rule_store_reader, idp_membership_sync, declass_registrar, '
    'rule_store_t6_owner, siegel_t6_eigner, vertrag_owner, rule_store_t6_writer, rule_store_t6_reader, declass_t6_registrar, '
    'vertrag_writer, vertrag_reader, receipt_registrar, cohort_publisher, gate_batch_prover, audit_verifikator, '
    'rs_writer_login, rs_reader_login, rs_idp_sync_login, rs_declass_login, '
    't6_rs_writer_login, t6_rs_reader_login, t6_declass_login, '
    'vertrag_writer_login, vertrag_reader_login, receipt_registrar_login, '
    'cohort_publisher_login, gate_batch_prover_login, audit_verifikator_login, rule_store_migrator, rule_store_auditor',
    datname
)
  FROM pg_database
  WHERE datname IN ('kern', 'keycloak', 'forgejo', 'enterprise') \gexec

-- Also revoke any drifted CONNECT on rule_store from enterprise/kern/keycloak/forgejo roles if present.
SELECT format('REVOKE CONNECT ON DATABASE rule_store FROM %I', rolname)
  FROM pg_roles
  WHERE rolname IN (
    'enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner',
    'kern_owner', 'kern_node', 'keycloak', 'forgejo'
  ) \gexec

-- 6. Connect into rule_store, lock search_path & public schema CREATE, and install btree_gist.
\connect rule_store
SET search_path = pg_catalog, public;
REVOKE CREATE ON SCHEMA public FROM PUBLIC,
    siegel_rs_eigner, rule_store_writer, rule_store_reader, idp_membership_sync, declass_registrar,
    rule_store_t6_owner, siegel_t6_eigner, vertrag_owner, rule_store_t6_writer, rule_store_t6_reader, declass_t6_registrar,
    vertrag_writer, vertrag_reader, receipt_registrar, cohort_publisher, gate_batch_prover, audit_verifikator,
    rs_writer_login, rs_reader_login, rs_idp_sync_login, rs_declass_login,
    t6_rs_writer_login, t6_rs_reader_login, t6_declass_login,
    vertrag_writer_login, vertrag_reader_login, receipt_registrar_login,
    cohort_publisher_login, gate_batch_prover_login, audit_verifikator_login, rule_store_migrator, rule_store_auditor;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;

-- 6b. Revoke temporary non-superuser bootstrap membership in rule_store_owner immediately after DB + extension setup
--     so ZERO login roles hold standing active (SET/INHERIT) membership in ANY owner role before $verify$ runs.
DO $db_owner_revoke$
BEGIN
    IF NOT (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = CURRENT_USER) THEN
        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_auth_members m
            JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
            JOIN pg_catalog.pg_roles mem ON mem.oid = m.member
            WHERE r.rolname = 'rule_store_owner'
              AND mem.rolname = CURRENT_USER
              AND (m.inherit_option OR m.set_option)
        ) THEN
            EXECUTE format('REVOKE INHERIT OPTION FOR %I FROM %I', 'rule_store_owner', CURRENT_USER);
            EXECUTE format('REVOKE SET OPTION FOR %I FROM %I', 'rule_store_owner', CURRENT_USER);
        END IF;
    END IF;
END
$db_owner_revoke$;

-- 7. Fail-closed security audit BEFORE writing passwords or enabling LOGIN on initial bootstrap.
DO $verify$
DECLARE
    managed_nologin text[] := ARRAY[
        'rule_store_owner', 'siegel_rs_eigner',
        'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
        'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
        'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
        'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
        'cohort_publisher', 'gate_batch_prover', 'audit_verifikator'
    ];
    owner_roles text[] := ARRAY[
        'rule_store_owner', 'siegel_rs_eigner',
        'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner'
    ];
    runtime_logins text[] := ARRAY[
        'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
        't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
        'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
        'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login'
    ];
    all_rs_roles text[] := ARRAY[
        'rule_store_owner', 'siegel_rs_eigner',
        'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
        'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
        'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
        'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
        'cohort_publisher', 'gate_batch_prover', 'audit_verifikator',
        'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
        't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
        'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
        'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login',
        'rule_store_migrator', 'rule_store_auditor'
    ];
BEGIN
    IF current_database() <> 'rule_store'
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = ANY (managed_nologin)
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
             AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolinherit) <> 18
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = ANY (runtime_logins)
             AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
             AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolinherit) <> 13
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'rule_store_auditor'
             AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
             AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolinherit) <> 1
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'rule_store_migrator'
             AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
             AND rolcreatedb AND rolcreaterole AND NOT rolinherit) <> 1
       OR (SELECT count(*) FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE d.datname = 'rule_store' AND r.rolname = 'rule_store_owner') <> 1
       -- Zero extra databases owned by rule_store_migrator or any rule_store role beyond database rule_store -> rule_store_owner.
       OR EXISTS (
           SELECT 1 FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
           WHERE r.rolname = ANY (all_rs_roles)
             AND NOT (d.datname = 'rule_store' AND r.rolname = 'rule_store_owner')
       )
       -- Zero standing active (SET or INHERIT) membership in ANY owner role (even for CURRENT_USER or migrator).
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           WHERE r.rolname = ANY (owner_roles)
             AND (m.inherit_option OR m.set_option)
       )
       -- Zero memberships held BY any managed NOLOGIN role or by rule_store_auditor.
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname = ANY (managed_nologin || ARRAY['rule_store_auditor'])
       )
       -- Zero role memberships granted BY rule_store_migrator (guards CREATEROLE/ADMIN drift).
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles g ON g.oid = m.grantor
           WHERE g.rolname = 'rule_store_migrator'
       )
       -- Exact 1:1 runtime login mappings (13 pairs, INHERIT FALSE, SET TRUE, ADMIN FALSE).
       OR (SELECT count(*)
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname = ANY (runtime_logins)
             AND NOT m.inherit_option AND m.set_option AND NOT m.admin_option
             AND (mem.rolname, r.rolname) IN (
                 ('rs_writer_login',         'rule_store_writer'),
                 ('rs_reader_login',         'rule_store_reader'),
                 ('rs_idp_sync_login',       'idp_membership_sync'),
                 ('rs_declass_login',        'declass_registrar'),
                 ('t6_rs_writer_login',      'rule_store_t6_writer'),
                 ('t6_rs_reader_login',      'rule_store_t6_reader'),
                 ('t6_declass_login',        'declass_t6_registrar'),
                 ('vertrag_writer_login',    'vertrag_writer'),
                 ('vertrag_reader_login',    'vertrag_reader'),
                 ('receipt_registrar_login', 'receipt_registrar'),
                 ('cohort_publisher_login',  'cohort_publisher'),
                 ('gate_batch_prover_login', 'gate_batch_prover'),
                 ('audit_verifikator_login', 'audit_verifikator')
             )) <> 13
       OR (SELECT count(*)
           FROM pg_auth_members m
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname = ANY (runtime_logins)) <> 13
       -- Migrator holds strictly ADMIN-only (INHERIT FALSE, SET FALSE, ADMIN TRUE) on the exact 18 managed roles (and no other roles).
       OR (SELECT count(*)
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname = 'rule_store_migrator'
             AND r.rolname = ANY (managed_nologin)
             AND NOT m.inherit_option AND NOT m.set_option AND m.admin_option) <> 18
       OR (SELECT count(*)
           FROM pg_auth_members m
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE mem.rolname = 'rule_store_migrator') <> 18
       -- Zero unauthorized cross-role membership onto any rule_store role.
       OR EXISTS (
           SELECT 1
           FROM pg_auth_members m
           JOIN pg_roles r ON r.oid = m.roleid
           JOIN pg_roles mem ON mem.oid = m.member
           WHERE r.rolname = ANY (all_rs_roles)
             AND mem.rolname <> CURRENT_USER
             AND mem.rolname <> 'rule_store_migrator'
             AND NOT (mem.rolname = ANY (runtime_logins))
       )
       -- Public & cross-database CONNECT isolation (both directions).
       OR has_database_privilege('public', 'rule_store', 'CONNECT')
       OR EXISTS (
           SELECT 1
           FROM pg_roles r
           WHERE r.rolname IN (
               'enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner',
               'kern_owner', 'kern_node', 'keycloak', 'forgejo'
           )
             AND has_database_privilege(r.rolname, 'rule_store', 'CONNECT')
       )
       OR EXISTS (
           SELECT 1
           FROM pg_database d
           CROSS JOIN unnest(all_rs_roles) AS r(rolname)
           WHERE d.datname IN ('kern', 'keycloak', 'forgejo', 'enterprise')
             AND has_database_privilege(r.rolname, d.datname, 'CONNECT')
       )
       OR has_schema_privilege('public', 'public', 'CREATE')
       -- rule_store_owner is pg_database_owner of rule_store (and NOLOGIN), so only non-db-owner roles must lack public CREATE.
       OR EXISTS (
           SELECT 1
           FROM unnest(all_rs_roles) AS r(rolname)
           WHERE r.rolname <> 'rule_store_owner'
             AND has_schema_privilege(r.rolname, 'public', 'CREATE')
       )
       OR NOT EXISTS (
           SELECT 1
           FROM pg_extension e
           JOIN pg_namespace n ON n.oid = e.extnamespace
           WHERE e.extname = 'btree_gist' AND n.nspname = 'public'
       )
       -- Cross-script regression guard: if enterprise_owner exists on this shared cluster, it must stay LOGIN-capable.
       OR EXISTS (
           SELECT 1 FROM pg_roles WHERE rolname = 'enterprise_owner' AND NOT rolcanlogin
       ) THEN
        RAISE EXCEPTION 'datenbank rule_store bootstrap: roles, extension, database, or grants are not as declared';
    END IF;
END
$verify$;

-- 8. Only after all checks pass: hash all 15 login passwords client-side and enable LOGIN.
\password rule_store_migrator
\password rule_store_auditor
\password rs_writer_login
\password rs_reader_login
\password rs_idp_sync_login
\password rs_declass_login
\password t6_rs_writer_login
\password t6_rs_reader_login
\password t6_declass_login
\password vertrag_writer_login
\password vertrag_reader_login
\password receipt_registrar_login
\password cohort_publisher_login
\password gate_batch_prover_login
\password audit_verifikator_login

ALTER ROLE rule_store_migrator LOGIN CREATEDB CREATEROLE NOINHERIT;
SELECT format('ALTER ROLE %I LOGIN NOCREATEDB NOCREATEROLE NOINHERIT', r)
  FROM unnest(ARRAY[
    'rule_store_auditor',
    'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
    't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
    'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
    'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login'
  ]) r \gexec

DO $verify_logins$
BEGIN
    IF (SELECT count(*) FROM pg_roles
        WHERE rolname IN (
            'rule_store_auditor',
            'rs_writer_login', 'rs_reader_login', 'rs_idp_sync_login', 'rs_declass_login',
            't6_rs_writer_login', 't6_rs_reader_login', 't6_declass_login',
            'vertrag_writer_login', 'vertrag_reader_login', 'receipt_registrar_login',
            'cohort_publisher_login', 'gate_batch_prover_login', 'audit_verifikator_login'
        )
          AND rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
          AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolinherit) <> 14
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname = 'rule_store_migrator'
             AND rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
             AND rolcreatedb AND rolcreaterole AND NOT rolinherit) <> 1
       OR (SELECT count(*) FROM pg_roles
           WHERE rolname IN (
               'rule_store_owner', 'siegel_rs_eigner',
               'rule_store_writer', 'rule_store_reader', 'idp_membership_sync', 'declass_registrar',
               'rule_store_t6_owner', 'siegel_t6_eigner', 'vertrag_owner',
               'rule_store_t6_writer', 'rule_store_t6_reader', 'declass_t6_registrar',
               'vertrag_writer', 'vertrag_reader', 'receipt_registrar',
               'cohort_publisher', 'gate_batch_prover', 'audit_verifikator'
           )
             AND NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls AND NOT rolreplication
             AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolinherit) <> 18 THEN
        RAISE EXCEPTION 'datenbank rule_store bootstrap: post-login role attributes are not as declared';
    END IF;
END
$verify_logins$;
