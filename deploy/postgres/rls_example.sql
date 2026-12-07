-- Row-level security example for Data Genie (PRODUCTION_READINESS.md, Phase 4.1).
--
-- Every query the API runs as datagenie_query starts with, in the same transaction:
--   set_config('datagenie.principal', '<principal>', true)   -- e.g. oidc-3f2a...
--   set_config('datagenie.role',      'analyst' | 'admin', true)
-- (app/db.py readonly_session). Policies can read them with current_setting(..., true).
-- The values come from the validated identity, never from the question text.
--
-- This file is an EXAMPLE, not applied by default: adapt the mapping table to how
-- your organization assigns data (regions, cost centres, accounts) and apply it
-- as the schema owner. Test with scripts/grants.py --verify plus your own cases.

-- 1. Who may see which region (maintained by the data owner, not by the app).
CREATE TABLE IF NOT EXISTS datagenie_region_access (
    principal text NOT NULL,
    region    text NOT NULL,
    PRIMARY KEY (principal, region)
);
REVOKE ALL ON datagenie_region_access FROM PUBLIC;
GRANT SELECT ON datagenie_region_access TO datagenie_query;

-- 2. Turn RLS on for a table that carries the restricting column.
ALTER TABLE dg_customers ENABLE ROW LEVEL SECURITY;
-- FORCE also applies the policy to the table owner; leave it off if seeding runs as owner.
-- ALTER TABLE dg_customers FORCE ROW LEVEL SECURITY;

-- 3. Admins see everything; others see only regions mapped to their principal.
--    With no principal set (a connection outside the API) nothing is visible.
DROP POLICY IF EXISTS datagenie_region_read ON dg_customers;
CREATE POLICY datagenie_region_read ON dg_customers
    FOR SELECT TO datagenie_query
    USING (
        current_setting('datagenie.role', true) = 'admin'
        OR EXISTS (
            SELECT 1 FROM datagenie_region_access a
            WHERE a.principal = current_setting('datagenie.principal', true)
              AND a.region = dg_customers.country
        )
    );

-- Joined tables (orders, payments, ...) need their own policy, usually through
-- the customer key, e.g.:
--   CREATE POLICY datagenie_region_read ON dg_orders FOR SELECT TO datagenie_query
--   USING (EXISTS (SELECT 1 FROM dg_customers c WHERE c.customer_id = dg_orders.customer_id));
-- (the subquery is itself filtered by the dg_customers policy).
--
-- Caching: query results are shared between users by default. With RLS set
-- RESULT_CACHE_PER_PRINCIPAL=true so each principal and role gets its own cached
-- rows. (The SQL cache stays shared: the SQL is the same for everyone, the rows are not.)
