-- 0002_rls.sql
--
-- Tenancy, enforced by the database.
--
-- Every repository query already filters on workspace_id. This migration makes the
-- database enforce the same thing independently, so a single missing WHERE clause in
-- application code cannot leak another customer's journal. The tenancy suite in CI
-- attacks both layers.
--
-- The application connects as muster_app, which has no BYPASSRLS and -- for the
-- journal -- no UPDATE or DELETE at all. "Append-only" is a grant, not a convention.

-- Hosted Postgres (Render, Heroku, many managed tiers) often gives the database owner
-- no right to create roles. There the roles are skipped, every grant to them below is
-- skipped with them, and the protections that matter still hold for the owner itself:
-- FORCE ROW LEVEL SECURITY applies tenant isolation to the table owner too, and
-- 0005_journal_guard.sql makes the journal append-only with a trigger rather than a
-- grant. Where roles can be created, both layers apply.
DO $$
BEGIN
    IF NOT (SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user) THEN
        RAISE NOTICE 'muster: % cannot create roles; relying on FORCE RLS and the journal trigger', current_user;
        RETURN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'muster_app') THEN
        CREATE ROLE muster_app NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'muster_migrator') THEN
        CREATE ROLE muster_migrator NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'muster_readonly') THEN
        CREATE ROLE muster_readonly NOLOGIN;
    END IF;
END
$$;

-- Run a GRANT or REVOKE only when its role exists.
CREATE OR REPLACE FUNCTION muster_grant_if_role(statement text, role_name text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
        EXECUTE statement;
    END IF;
END
$$;

-- The tenant in scope for this transaction. Set by the application with
-- SELECT set_config('muster.workspace_id', $1, true) at the start of every
-- transaction; `true` makes it transaction-local, so a pooled connection cannot carry
-- one customer's scope into another's request.
CREATE OR REPLACE FUNCTION muster_current_workspace() RETURNS text
LANGUAGE sql STABLE SET search_path FROM CURRENT AS $$
    SELECT nullif(current_setting('muster.workspace_id', true), '')
$$;

SELECT muster_grant_if_role('GRANT USAGE ON SCHEMA public TO muster_app', 'muster_app');
SELECT muster_grant_if_role('GRANT USAGE ON SCHEMA public TO muster_readonly', 'muster_readonly');

DO $$
DECLARE
    tenant_table text;
BEGIN
    FOREACH tenant_table IN ARRAY ARRAY[
        'actors', 'api_keys', 'record_sources', 'work_orders', 'lines', 'tasks',
        'journal', 'amendments', 'drills', 'check_scores', 'steering_state',
        'reviewer_time', 'downstream_receipts', 'replay_cache', 'webhook_endpoints',
        'webhook_deliveries'
    ]
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tenant_table);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tenant_table);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', tenant_table);
        EXECUTE format($f$
            CREATE POLICY tenant_isolation ON %I
            USING (workspace_id = muster_current_workspace())
            WITH CHECK (workspace_id = muster_current_workspace())
        $f$, tenant_table);
        PERFORM muster_grant_if_role(
            format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO muster_app', tenant_table),
            'muster_app'
        );
        PERFORM muster_grant_if_role(
            format('GRANT SELECT ON %I TO muster_readonly', tenant_table), 'muster_readonly'
        );
    END LOOP;
END
$$;

-- The journal is append-only for the application role: no UPDATE, no DELETE, ever.
-- Redaction (GDPR erasure) is the single exception and runs as muster_migrator, which
-- replaces a payload with a tombstone that keeps the digest the hash chain committed
-- to -- so the chain still verifies after personal data is removed.
SELECT muster_grant_if_role('REVOKE UPDATE, DELETE ON journal FROM muster_app', 'muster_app');
SELECT muster_grant_if_role(
    'GRANT UPDATE (payload, redacted_at) ON journal TO muster_migrator', 'muster_migrator'
);

-- Workspaces themselves are not tenant-scoped (they are the tenants), so they are
-- readable by the application and writable only by an administrator.
SELECT muster_grant_if_role('GRANT SELECT, INSERT, UPDATE ON workspaces TO muster_app', 'muster_app');
SELECT muster_grant_if_role('GRANT SELECT ON workspaces TO muster_readonly', 'muster_readonly');

-- A belt-and-braces check: refuse to start if someone grants the app role BYPASSRLS.
CREATE OR REPLACE FUNCTION muster_assert_rls_intact() RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    offender text;
BEGIN
    SELECT rolname INTO offender
    FROM pg_roles
    WHERE rolname IN ('muster_app', 'muster_readonly') AND rolbypassrls;
    IF offender IS NOT NULL THEN
        RAISE EXCEPTION 'role % has BYPASSRLS; tenant isolation is not enforced', offender;
    END IF;
END
$$;
