-- =============================================================================
-- NeuroQuant Canonical PostgreSQL Row-Level Security (RLS) Policy Definition
-- Standardized Session GUCs (set by backend/app/core/security.py:set_rls_context):
--   - app.user_id   : UUID string of the authenticated internal users.id
--   - app.auth_id   : Supabase auth.users UUID string
--   - app.is_system : 'true' for trusted background/system tasks, else 'false'
-- Idempotent: safe to run repeatedly on live databases.
-- =============================================================================

-- RLS Helper Functions
CREATE OR REPLACE FUNCTION current_auth_id() RETURNS text AS $$
BEGIN
    RETURN NULLIF(current_setting('app.auth_id', true), '');
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
$$ LANGUAGE plpgsql STABLE;

CREATE OR REPLACE FUNCTION current_user_id() RETURNS uuid AS $$
BEGIN
    RETURN NULLIF(current_setting('app.user_id', true), '')::uuid;
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
$$ LANGUAGE plpgsql STABLE;

CREATE OR REPLACE FUNCTION is_system() RETURNS boolean AS $$
BEGIN
    RETURN current_setting('app.is_system', true) = 'true';
EXCEPTION WHEN OTHERS THEN
    RETURN false;
END;
$$ LANGUAGE plpgsql STABLE;

-- Non-recursive org-membership helpers.
-- SECURITY DEFINER avoids PostgreSQL error 42P17 ("infinite recursion detected
-- in policy for relation org_members") when RLS policies on org_members or
-- org-scoped tables check the caller's own active memberships.
CREATE OR REPLACE FUNCTION current_user_org_ids() RETURNS SETOF uuid AS $$
    SELECT organization_id
    FROM public.org_members
    WHERE user_id = current_user_id()
      AND status = 'active';
$$ LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public;

CREATE OR REPLACE FUNCTION current_user_admin_org_ids() RETURNS SETOF uuid AS $$
    SELECT organization_id
    FROM public.org_members
    WHERE user_id = current_user_id()
      AND status = 'active'
      AND upper(role) IN ('OWNER', 'ADMIN');
$$ LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public;

-- Ensure least-privilege role nq_api exists with explicit non-privileged attributes
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'nq_api') THEN
        CREATE ROLE nq_api NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    ELSE
        ALTER ROLE nq_api NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO nq_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nq_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO nq_api;

-- Least-privilege defaults for any future tables/sequences/functions in public
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM nq_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM nq_api;

-- Enable & FORCE RLS across ALL 48 application tables (idempotent)
DO $$
DECLARE
    tbl text;
    all_tables text[] := ARRAY[
        -- Identity & Org
        'users', 'organizations', 'org_members', 'usage_counters', 'api_keys', 'invitations',
        -- Market Data & Reference
        'exchanges', 'instruments', 'instrument_aliases', 'market_calendar', 'ohlcv', 'quote_snapshots',
        -- Operational & Audit
        'ingestion_runs', 'data_quality_events', 'audit_log', 'idempotency_keys',
        -- Research & ML
        'datasets', 'experiments', 'model_registry', 'predictions', 'model_explanations',
        'feature_vectors', 'regime_states', 'model_artifacts', 'model_metrics', 'ml_predictions',
        'ensemble_signals', 'news_sentiment', 'blog_posts',
        -- Ledger & Paper Trading
        'paper_accounts', 'paper_ledger_entries', 'paper_wallets', 'paper_orders', 'paper_positions',
        -- User Features & Auth Security
        'alerts', 'alert_events', 'backtest_jobs', 'auto_trade_settings',
        'notifications', 'trade_journals', 'user_watchlists',
        'email_otps', 'email_jobs', 'csrf_tokens',
        -- Billing
        'plans', 'plan_entitlements', 'organization_subscriptions', 'payment_events'
    ];
BEGIN
    FOREACH tbl IN ARRAY all_tables LOOP
        IF to_regclass('public.' || tbl) IS NOT NULL THEN
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
            EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', tbl);
        END IF;
    END LOOP;
END
$$;

-- Append-only audit log enforcement
DO $$
BEGIN
    IF to_regclass('public.audit_log') IS NOT NULL THEN
        REVOKE UPDATE, DELETE ON public.audit_log FROM nq_api;
    END IF;
END
$$;

-- Helper block: recreate policies cleanly and idempotently
DO $$
DECLARE
    tbl text;
    public_read_tables text[] := ARRAY[
        'exchanges', 'instruments', 'instrument_aliases', 'market_calendar', 'ohlcv', 'quote_snapshots',
        'ingestion_runs', 'data_quality_events', 'datasets', 'experiments', 'model_registry',
        'predictions', 'model_explanations', 'plans', 'plan_entitlements', 'blog_posts',
        'news_sentiment', 'ensemble_signals', 'feature_vectors', 'regime_states',
        'model_artifacts', 'model_metrics', 'ml_predictions'
    ];
    user_owned_tables text[] := ARRAY[
        'paper_wallets', 'paper_orders', 'paper_positions', 'paper_accounts',
        'backtest_jobs', 'auto_trade_settings', 'notifications', 'trade_journals',
        'user_watchlists', 'csrf_tokens'
    ];
    system_only_tables text[] := ARRAY[
        'email_otps', 'email_jobs', 'payment_events', 'idempotency_keys'
    ];
BEGIN
    -- 1. Public-read / System-write tables
    FOREACH tbl IN ARRAY public_read_tables LOOP
        IF to_regclass('public.' || tbl) IS NOT NULL THEN
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_system', tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_read', tbl);
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR ALL USING (is_system()) WITH CHECK (is_system())',
                tbl || '_system', tbl
            );
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT USING (true)',
                tbl || '_read', tbl
            );
        END IF;
    END LOOP;

    -- 2. User-owned tables: full CRUD limited to owning user_id (or system)
    FOREACH tbl IN ARRAY user_owned_tables LOOP
        IF to_regclass('public.' || tbl) IS NOT NULL THEN
            EXECUTE format('DROP POLICY IF EXISTS system_all ON public.%I', tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', 'select_own_' || tbl, tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_system', tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_select_own', tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_insert_own', tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_update_own', tbl);
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_delete_own', tbl);
            EXECUTE format('DROP POLICY IF EXISTS accounts_system ON public.%I', tbl);
            EXECUTE format('DROP POLICY IF EXISTS accounts_self ON public.%I', tbl);

            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR ALL USING (is_system()) WITH CHECK (is_system())',
                tbl || '_system', tbl
            );
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT USING (user_id = current_user_id())',
                tbl || '_select_own', tbl
            );
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR INSERT WITH CHECK (user_id = current_user_id())',
                tbl || '_insert_own', tbl
            );
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR UPDATE USING (user_id = current_user_id()) WITH CHECK (user_id = current_user_id())',
                tbl || '_update_own', tbl
            );
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR DELETE USING (user_id = current_user_id())',
                tbl || '_delete_own', tbl
            );
        END IF;
    END LOOP;

    -- 3. System-only internal tables
    FOREACH tbl IN ARRAY system_only_tables LOOP
        IF to_regclass('public.' || tbl) IS NOT NULL THEN
            EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_system', tbl);
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR ALL USING (is_system()) WITH CHECK (is_system())',
                tbl || '_system', tbl
            );
        END IF;
    END LOOP;
END
$$;

-- 4. Explicit policies for identity, org-scoped, ledger, alerts, billing, and audit_log

-- users
DROP POLICY IF EXISTS users_system ON public.users;
DROP POLICY IF EXISTS users_self ON public.users;
CREATE POLICY users_system ON public.users FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY users_self ON public.users FOR ALL
    USING (auth_id = current_auth_id() OR id = current_user_id())
    WITH CHECK (auth_id = current_auth_id() OR id = current_user_id());

-- organizations
DROP POLICY IF EXISTS org_system ON public.organizations;
DROP POLICY IF EXISTS org_member ON public.organizations;
CREATE POLICY org_system ON public.organizations FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY org_member ON public.organizations FOR SELECT
    USING (id IN (SELECT current_user_org_ids()));

-- org_members
DROP POLICY IF EXISTS org_members_system ON public.org_members;
DROP POLICY IF EXISTS org_members_self ON public.org_members;
CREATE POLICY org_members_system ON public.org_members FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY org_members_self ON public.org_members FOR SELECT
    USING (
        user_id = current_user_id()
        OR organization_id IN (SELECT current_user_org_ids())
    );

-- usage_counters
DROP POLICY IF EXISTS usage_counters_system ON public.usage_counters;
DROP POLICY IF EXISTS usage_counters_read ON public.usage_counters;
CREATE POLICY usage_counters_system ON public.usage_counters FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY usage_counters_read ON public.usage_counters FOR SELECT
    USING (
        user_id = current_user_id()
        OR organization_id IN (SELECT current_user_org_ids())
    );

-- api_keys
DROP POLICY IF EXISTS api_keys_system ON public.api_keys;
DROP POLICY IF EXISTS api_keys_select ON public.api_keys;
DROP POLICY IF EXISTS api_keys_admin_write ON public.api_keys;
CREATE POLICY api_keys_system ON public.api_keys FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY api_keys_select ON public.api_keys FOR SELECT
    USING (organization_id IN (SELECT current_user_org_ids()));
CREATE POLICY api_keys_admin_write ON public.api_keys FOR ALL
    USING (organization_id IN (SELECT current_user_admin_org_ids()))
    WITH CHECK (organization_id IN (SELECT current_user_admin_org_ids()));

-- invitations
DROP POLICY IF EXISTS invitations_system ON public.invitations;
DROP POLICY IF EXISTS invitations_select ON public.invitations;
DROP POLICY IF EXISTS invitations_admin_write ON public.invitations;
CREATE POLICY invitations_system ON public.invitations FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY invitations_select ON public.invitations FOR SELECT
    USING (
        organization_id IN (SELECT current_user_org_ids())
        OR lower(email) = (SELECT lower(u.email) FROM public.users u WHERE u.id = current_user_id())
    );
CREATE POLICY invitations_admin_write ON public.invitations FOR ALL
    USING (organization_id IN (SELECT current_user_admin_org_ids()))
    WITH CHECK (organization_id IN (SELECT current_user_admin_org_ids()));

-- organization_subscriptions
DROP POLICY IF EXISTS org_subscriptions_system ON public.organization_subscriptions;
DROP POLICY IF EXISTS org_subscriptions_select ON public.organization_subscriptions;
CREATE POLICY org_subscriptions_system ON public.organization_subscriptions FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY org_subscriptions_select ON public.organization_subscriptions FOR SELECT
    USING (organization_id IN (SELECT current_user_org_ids()));

-- paper_ledger_entries
DROP POLICY IF EXISTS ledger_system ON public.paper_ledger_entries;
DROP POLICY IF EXISTS ledger_read ON public.paper_ledger_entries;
DROP POLICY IF EXISTS ledger_insert ON public.paper_ledger_entries;
CREATE POLICY ledger_system ON public.paper_ledger_entries FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY ledger_read ON public.paper_ledger_entries FOR SELECT
    USING (account_id IN (SELECT id FROM public.paper_accounts WHERE user_id = current_user_id()));
CREATE POLICY ledger_insert ON public.paper_ledger_entries FOR INSERT
    WITH CHECK (account_id IN (SELECT id FROM public.paper_accounts WHERE user_id = current_user_id()));

-- alerts
DROP POLICY IF EXISTS alerts_system ON public.alerts;
DROP POLICY IF EXISTS alerts_own_all ON public.alerts;
CREATE POLICY alerts_system ON public.alerts FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY alerts_own_all ON public.alerts FOR ALL
    USING (
        user_id = current_user_id()
        OR organization_id IN (SELECT current_user_org_ids())
    )
    WITH CHECK (
        user_id = current_user_id()
        OR organization_id IN (SELECT current_user_org_ids())
    );

-- alert_events
DROP POLICY IF EXISTS alert_events_system ON public.alert_events;
DROP POLICY IF EXISTS alert_events_select ON public.alert_events;
CREATE POLICY alert_events_system ON public.alert_events FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY alert_events_select ON public.alert_events FOR SELECT
    USING (organization_id IN (SELECT current_user_org_ids()));

-- audit_log (append-only for nq_api)
DROP POLICY IF EXISTS audit_log_system ON public.audit_log;
DROP POLICY IF EXISTS audit_log_select ON public.audit_log;
DROP POLICY IF EXISTS audit_log_insert ON public.audit_log;
CREATE POLICY audit_log_system ON public.audit_log FOR ALL USING (is_system()) WITH CHECK (is_system());
CREATE POLICY audit_log_select ON public.audit_log FOR SELECT
    USING (
        actor_user_id = current_user_id()
        OR organization_id IN (SELECT current_user_admin_org_ids())
    );
CREATE POLICY audit_log_insert ON public.audit_log FOR INSERT
    WITH CHECK (
        current_setting('app.is_system', true) = 'true'
        OR actor_user_id::text = current_setting('app.user_id', true)
    );
