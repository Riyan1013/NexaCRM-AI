-- ============================================================================
-- NexaCRM AI — Final MVP database schema
-- PostgreSQL 15+ / Supabase
-- Architecture decisions:
--   * WooCommerce is the source of truth; synchronization is one-way.
--   * One WooCommerce store is supported by this MVP.
--   * FastAPI is the only application access path; the browser never connects
--     directly to the database using privileged credentials.
--   * Guest profiles are NOT uniquely identified by email/name. The backend
--     must not merge people automatically. Possible matches require review.
--   * Order billing details and order-item prices are immutable snapshots from
--     the purchase; CRM linking does not rewrite those snapshots.
--   * AI receives minimized, non-identifying metrics; never send raw PII.
--   * AI communication drafts require human review. This schema does not send
--     messages and does not implement a delivery integration.
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 1. Helper functions
-- ----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION is_revenue_status(p_status text)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT p_status IN ('processing', 'completed', 'refunded');
$$;

-- A matching aid only. It is deliberately NOT unique and must never be treated
-- as proof that two guest orders belong to the same person.
CREATE OR REPLACE FUNCTION make_guest_identity_key(
    p_email text,
    p_first text,
    p_last text
)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT CASE
        WHEN NULLIF(lower(btrim(p_email)), '') IS NULL THEN NULL
        ELSE lower(btrim(p_email)) || chr(31)
          || lower(regexp_replace(btrim(coalesce(p_first, '')), '\s+', ' ', 'g'))
          || chr(31)
          || lower(regexp_replace(btrim(coalesce(p_last, '')), '\s+', ' ', 'g'))
    END;
$$;

-- Guest profiles may be linked only to registered WooCommerce customers.
-- The link is a reviewed relationship; it never moves orders or rewrites
-- billing snapshots.
CREATE OR REPLACE FUNCTION guard_customer_identity()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    target_type text;
BEGIN
    IF TG_OP = 'UPDATE'
       AND NEW.customer_type IS DISTINCT FROM OLD.customer_type THEN
        RAISE EXCEPTION
            'customer_type is immutable; link a guest to a registered customer instead'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.linked_customer_id IS NOT NULL THEN
        IF NEW.linked_customer_id = NEW.id THEN
            RAISE EXCEPTION 'A customer cannot be linked to itself'
                USING ERRCODE = 'check_violation';
        END IF;

        SELECT customer_type
          INTO target_type
          FROM customers
         WHERE id = NEW.linked_customer_id;

        IF target_type IS DISTINCT FROM 'registered' THEN
            RAISE EXCEPTION
                'linked_customer_id must reference an existing registered customer'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

-- ----------------------------------------------------------------------------
-- 2. Customers
-- ----------------------------------------------------------------------------

CREATE TABLE customers (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- WooCommerce identity. Registered customers have an ID; guests do not.
    woo_customer_id     bigint UNIQUE,
    customer_type       text NOT NULL DEFAULT 'guest',
    email               text,
    email_normalized    text GENERATED ALWAYS AS (lower(btrim(email))) STORED,
    guest_identity_key  text GENERATED ALWAYS AS (
        CASE WHEN customer_type = 'guest'
             THEN make_guest_identity_key(email, first_name, last_name)
        END
    ) STORED,

    -- WooCommerce-owned profile fields; sync may refresh these.
    first_name          text,
    last_name           text,
    phone               text,
    company             text,
    country             text,
    state               text,
    city                text,
    postcode            text,
    billing_address     jsonb,
    shipping_address    jsonb,
    is_paying_customer  boolean NOT NULL DEFAULT false,
    woo_created_at      timestamptz,
    woo_modified_at     timestamptz,
    raw_data            jsonb,

    -- NexaCRM-owned fields; WooCommerce sync must not overwrite these.
    notes               text,
    tags                text[] NOT NULL DEFAULT '{}',
    email_opt_out       boolean NOT NULL DEFAULT false,

    -- Human-reviewed guest -> registered customer relationship.
    linked_customer_id  uuid REFERENCES customers(id) ON DELETE RESTRICT,
    link_decision       text,
    link_reviewed_by    uuid,
    link_reviewed_at    timestamptz,

    synced_at           timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_customers_type
        CHECK (customer_type IN ('registered', 'guest')),

    CONSTRAINT ck_customers_type_matches_woo_id
        CHECK (
            (customer_type = 'registered' AND woo_customer_id IS NOT NULL)
            OR
            (customer_type = 'guest' AND woo_customer_id IS NULL)
        ),

    CONSTRAINT ck_customers_woo_id_positive
        CHECK (woo_customer_id IS NULL OR woo_customer_id > 0),

    CONSTRAINT ck_customers_email_not_blank
        CHECK (email IS NULL OR btrim(email) <> ''),

    CONSTRAINT ck_customers_guest_email
        CHECK (customer_type <> 'guest' OR email IS NOT NULL),

    CONSTRAINT ck_customers_link_decision
        CHECK (link_decision IS NULL OR link_decision IN ('confirmed', 'rejected')),

    CONSTRAINT ck_customers_link_state
        CHECK (
            (link_decision IS NULL
                AND linked_customer_id IS NULL
                AND link_reviewed_by IS NULL
                AND link_reviewed_at IS NULL)
            OR
            (link_decision = 'confirmed'
                AND linked_customer_id IS NOT NULL
                AND link_reviewed_by IS NOT NULL
                AND link_reviewed_at IS NOT NULL)
            OR
            (link_decision = 'rejected'
                AND linked_customer_id IS NULL
                AND link_reviewed_by IS NOT NULL
                AND link_reviewed_at IS NOT NULL)
        ),

    CONSTRAINT ck_customers_only_guests_can_be_linked
        CHECK (
            customer_type = 'guest'
            OR (
                linked_customer_id IS NULL
                AND link_decision IS NULL
                AND link_reviewed_by IS NULL
                AND link_reviewed_at IS NULL
            )
        )
);

-- These indexes support search and candidate matching. None merges identities.
CREATE INDEX idx_customers_last_name
    ON customers(last_name);
CREATE INDEX idx_customers_country
    ON customers(country);
CREATE INDEX idx_customers_email_normalized
    ON customers(email_normalized);
CREATE INDEX idx_customers_guest_identity_key
    ON customers(guest_identity_key)
    WHERE guest_identity_key IS NOT NULL;
CREATE INDEX idx_customers_linked_customer
    ON customers(linked_customer_id)
    WHERE linked_customer_id IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 3. Products
-- ----------------------------------------------------------------------------

CREATE TABLE products (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    woo_product_id  bigint NOT NULL UNIQUE,
    name            text NOT NULL,
    slug            text,
    sku             text,
    product_type    text,
    status          text NOT NULL DEFAULT 'publish',
    regular_price   numeric(14,4),
    price           numeric(14,4),
    stock_status    text,
    stock_quantity  integer,
    categories      jsonb NOT NULL DEFAULT '[]'::jsonb,
    image_url       text,
    woo_created_at  timestamptz,
    woo_modified_at timestamptz,
    deleted_at      timestamptz,
    raw_data        jsonb,
    synced_at       timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_products_woo_id_positive
        CHECK (woo_product_id > 0),
    CONSTRAINT ck_products_prices_non_negative
        CHECK (
            (regular_price IS NULL OR regular_price >= 0)
            AND (price IS NULL OR price >= 0)
        ),
    -- WooCommerce legitimately reports negative stock quantities.
-- Preserve the original value; never clamp it to zero or NULL.
    CONSTRAINT ck_products_stock_quantity
        CHECK (stock_quantity IS NULL OR stock_quantity >= -1000000),
    CONSTRAINT ck_products_categories_array
        CHECK (jsonb_typeof(categories) = 'array')
);

CREATE INDEX idx_products_sku
    ON products(sku)
    WHERE sku IS NOT NULL AND sku <> '';
CREATE INDEX idx_products_status
    ON products(status);
CREATE INDEX idx_products_active
    ON products(woo_product_id)
    WHERE deleted_at IS NULL;

-- ----------------------------------------------------------------------------
-- 4. Orders
-- ----------------------------------------------------------------------------

CREATE TABLE orders (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    woo_order_id            bigint NOT NULL UNIQUE,
    order_number            text NOT NULL,

    -- NULL is allowed for guest orders that cannot safely be linked.
    customer_id             uuid REFERENCES customers(id) ON DELETE SET NULL,
    woo_customer_id         bigint,

    status                  text NOT NULL,
    currency                text NOT NULL,
    total                   numeric(14,4) NOT NULL,
    total_tax               numeric(14,4) NOT NULL DEFAULT 0,
    shipping_total          numeric(14,4) NOT NULL DEFAULT 0,
    discount_total          numeric(14,4) NOT NULL DEFAULT 0,
    refunded_total          numeric(14,4) NOT NULL DEFAULT 0,

    net_total               numeric(14,4)
        GENERATED ALWAYS AS (total - refunded_total) STORED,
    refund_state            text
        GENERATED ALWAYS AS (
            CASE
                WHEN refunded_total = 0 THEN 'none'
                WHEN refunded_total = total THEN 'full'
                ELSE 'partial'
            END
        ) STORED,

    payment_method          text,
    payment_method_title    text,

    -- Billing snapshot from WooCommerce at order time.
    billing_first_name      text,
    billing_last_name       text,
    billing_company         text,
    billing_email           text,
    billing_email_normalized text
        GENERATED ALWAYS AS (lower(btrim(billing_email))) STORED,
    billing_guest_key       text
        GENERATED ALWAYS AS (
            make_guest_identity_key(
                billing_email, billing_first_name, billing_last_name
            )
        ) STORED,
    billing_phone           text,
    billing_address_1       text,
    billing_address_2       text,
    billing_city            text,
    billing_state           text,
    billing_postcode        text,
    billing_country         text,
    shipping_address        jsonb,

    woo_created_at          timestamptz NOT NULL,
    woo_modified_at         timestamptz,
    paid_at                 timestamptz,
    completed_at            timestamptz,

    raw_data                jsonb,
    synced_at               timestamptz,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_orders_woo_id_positive
        CHECK (woo_order_id > 0),
    CONSTRAINT ck_orders_woo_customer_positive
        CHECK (woo_customer_id IS NULL OR woo_customer_id > 0),
    CONSTRAINT ck_orders_currency
        CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_orders_billing_email_not_blank
        CHECK (billing_email IS NULL OR btrim(billing_email) <> ''),
    CONSTRAINT ck_orders_total_non_negative
        CHECK (total >= 0),
    CONSTRAINT ck_orders_total_tax_non_negative
        CHECK (total_tax >= 0),
    CONSTRAINT ck_orders_shipping_non_negative
        CHECK (shipping_total >= 0),
    CONSTRAINT ck_orders_discount_non_negative
        CHECK (discount_total >= 0),
    CONSTRAINT ck_orders_refund_non_negative
        CHECK (refunded_total >= 0),
    CONSTRAINT ck_orders_refund_not_above_total
        CHECK (refunded_total <= total),
    CONSTRAINT ck_orders_refunded_status
        CHECK (status <> 'refunded' OR refunded_total = total)
);

CREATE INDEX idx_orders_customer_created
    ON orders(customer_id, woo_created_at DESC);
CREATE INDEX idx_orders_status
    ON orders(status);
CREATE INDEX idx_orders_created
    ON orders(woo_created_at DESC);
CREATE INDEX idx_orders_billing_email
    ON orders(billing_email_normalized);
CREATE INDEX idx_orders_unlinked_guest_key
    ON orders(billing_guest_key)
    WHERE customer_id IS NULL AND billing_guest_key IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 5. Order items
-- ----------------------------------------------------------------------------

CREATE TABLE order_items (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id            uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    woo_item_id         bigint NOT NULL,

    -- Product link is optional; purchase snapshots remain authoritative.
    product_id          uuid REFERENCES products(id) ON DELETE SET NULL,
    woo_product_id      bigint,
    woo_variation_id    bigint,

    sku                 text,
    name                text NOT NULL,
    quantity            integer NOT NULL,
    unit_price          numeric(14,4) NOT NULL,
    line_subtotal       numeric(14,4) NOT NULL,
    line_total           numeric(14,4) NOT NULL,
    line_tax             numeric(14,4) NOT NULL DEFAULT 0,

    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_order_items_order_woo_item
        UNIQUE(order_id, woo_item_id),
    CONSTRAINT ck_order_items_woo_item_positive
        CHECK (woo_item_id > 0),
    CONSTRAINT ck_order_items_quantity_positive
        CHECK (quantity > 0),
    CONSTRAINT ck_order_items_unit_price_non_negative
        CHECK (unit_price >= 0),
    CONSTRAINT ck_order_items_line_subtotal_non_negative
        CHECK (line_subtotal >= 0),
    CONSTRAINT ck_order_items_line_total_non_negative
        CHECK (line_total >= 0),
    CONSTRAINT ck_order_items_line_tax_non_negative
        CHECK (line_tax >= 0),
    CONSTRAINT ck_order_items_woo_product_positive
        CHECK (woo_product_id IS NULL OR woo_product_id > 0),
    CONSTRAINT ck_order_items_woo_variation_positive
        CHECK (woo_variation_id IS NULL OR woo_variation_id > 0)
);

CREATE INDEX idx_order_items_product
    ON order_items(product_id);
CREATE INDEX idx_order_items_woo_product
    ON order_items(woo_product_id);

-- ----------------------------------------------------------------------------
-- 6. Synchronization logs
-- ----------------------------------------------------------------------------

CREATE TABLE sync_logs (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_type     text NOT NULL,
    sync_mode       text NOT NULL,
    triggered_by    text NOT NULL DEFAULT 'manual',
    status          text NOT NULL DEFAULT 'running',
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,

    -- FastAPI must refresh heartbeat_at during long-running work.
    -- The backend may mark a run abandoned only after its lease has expired.
    heartbeat_at    timestamptz NOT NULL DEFAULT now(),
    lease_seconds   integer NOT NULL DEFAULT 300,

    modified_after  timestamptz,
    watermark_to    timestamptz,

    pages_fetched   integer NOT NULL DEFAULT 0,
    records_fetched integer NOT NULL DEFAULT 0,
    records_created integer NOT NULL DEFAULT 0,
    records_updated integer NOT NULL DEFAULT 0,
    records_skipped integer NOT NULL DEFAULT 0,
    records_failed  integer NOT NULL DEFAULT 0,
    error_message   text,
    error_details   jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_sync_entity
        CHECK (entity_type IN ('customers', 'products', 'orders')),
    CONSTRAINT ck_sync_mode
        CHECK (sync_mode IN ('full', 'incremental')),
    CONSTRAINT ck_sync_trigger
        CHECK (triggered_by IN ('manual', 'scheduled', 'webhook')),
    CONSTRAINT ck_sync_status
        CHECK (status IN ('running', 'succeeded', 'partial', 'failed', 'abandoned')),
    CONSTRAINT ck_sync_finished
        CHECK (
            (status = 'running' AND finished_at IS NULL)
            OR
            (status <> 'running' AND finished_at IS NOT NULL)
        ),
    CONSTRAINT ck_sync_lease_positive
        CHECK (lease_seconds > 0),
    CONSTRAINT ck_sync_heartbeat_order
        CHECK (heartbeat_at >= started_at),
    CONSTRAINT ck_sync_counts_non_negative
        CHECK (
            pages_fetched >= 0
            AND records_fetched >= 0
            AND records_created >= 0
            AND records_updated >= 0
            AND records_skipped >= 0
            AND records_failed >= 0
        )
);

CREATE INDEX idx_sync_logs_entity_started
    ON sync_logs(entity_type, started_at DESC);
CREATE INDEX idx_sync_logs_entity_status_started
    ON sync_logs(entity_type, status, started_at DESC);

-- Prevent concurrent syncs for the same entity. Different entity types may
-- synchronize independently.
CREATE UNIQUE INDEX uq_sync_logs_one_running_per_entity
    ON sync_logs(entity_type)
    WHERE status = 'running';

-- ----------------------------------------------------------------------------
-- 7. AI insights
-- ----------------------------------------------------------------------------

CREATE TABLE ai_insights (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id         uuid REFERENCES customers(id) ON DELETE SET NULL,
    insight_type        text NOT NULL,
    title               text NOT NULL,
    summary             text NOT NULL,
    recommendations     jsonb NOT NULL DEFAULT '[]'::jsonb,
    priority            text,
    status              text NOT NULL DEFAULT 'active',
    metrics_snapshot    jsonb NOT NULL DEFAULT '{}'::jsonb,
    model_name          text NOT NULL,
    prompt_version      text,
    generated_at        timestamptz NOT NULL DEFAULT now(),
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_ai_insight_type
        CHECK (insight_type IN (
            'customer_summary',
            'purchase_pattern',
            'churn_risk',
            'engagement_recommendation',
            'store_overview'
        )),
    CONSTRAINT ck_ai_insight_priority
        CHECK (priority IS NULL OR priority IN ('low', 'medium', 'high')),
    CONSTRAINT ck_ai_insight_status
        CHECK (status IN ('active', 'dismissed', 'actioned', 'superseded')),
    CONSTRAINT ck_ai_insight_recommendations_array
        CHECK (jsonb_typeof(recommendations) = 'array'),
    CONSTRAINT ck_ai_insight_metrics_object
        CHECK (jsonb_typeof(metrics_snapshot) = 'object'),
    CONSTRAINT ck_ai_insight_scope
        CHECK (
            (insight_type = 'store_overview' AND customer_id IS NULL)
            OR
            (insight_type <> 'store_overview' AND customer_id IS NOT NULL)
        )
);

CREATE INDEX idx_ai_insights_customer_created
    ON ai_insights(customer_id, created_at DESC);
CREATE INDEX idx_ai_insights_type_active
    ON ai_insights(insight_type)
    WHERE status = 'active';

-- ----------------------------------------------------------------------------
-- 8. AI communication drafts and human review
-- ----------------------------------------------------------------------------

CREATE TABLE communications (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id     uuid NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    order_id        uuid REFERENCES orders(id) ON DELETE SET NULL,
    insight_id      uuid REFERENCES ai_insights(id) ON DELETE SET NULL,
    channel         text NOT NULL DEFAULT 'email',
    purpose         text NOT NULL,
    subject         text,
    body            text NOT NULL,
    status          text NOT NULL DEFAULT 'draft',
    generated_by    text NOT NULL DEFAULT 'ai',

    -- Set by FastAPI from the authenticated session, never trusted from
    -- arbitrary browser-supplied input.
    reviewed_by     uuid,
    reviewed_at     timestamptz,
    sent_at         timestamptz,
    error_message   text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_communications_channel
        CHECK (channel IN ('email', 'sms', 'whatsapp')),
    CONSTRAINT ck_communications_status
        CHECK (status IN ('draft', 'approved', 'sent', 'failed', 'discarded')),
    CONSTRAINT ck_communications_generated_by
        CHECK (generated_by IN ('ai', 'human')),
    CONSTRAINT ck_communications_review_before_approval
        CHECK (
            status NOT IN ('approved', 'sent')
            OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)
        ),
    CONSTRAINT ck_communications_sent_at
        CHECK (
            (status = 'sent' AND sent_at IS NOT NULL)
            OR
            (status <> 'sent' AND sent_at IS NULL)
        )
);

CREATE INDEX idx_communications_customer
    ON communications(customer_id, created_at DESC);
CREATE INDEX idx_communications_status
    ON communications(status);
CREATE INDEX idx_communications_order
    ON communications(order_id);
CREATE INDEX idx_communications_insight
    ON communications(insight_id);

-- ----------------------------------------------------------------------------
-- 9. Reviewer foreign keys (Supabase Auth when available)
-- ----------------------------------------------------------------------------

DO $$
BEGIN
    IF to_regclass('auth.users') IS NOT NULL THEN
        ALTER TABLE communications
            ADD CONSTRAINT fk_communications_reviewed_by
            FOREIGN KEY (reviewed_by)
            REFERENCES auth.users(id)
            ON DELETE RESTRICT;

        ALTER TABLE customers
            ADD CONSTRAINT fk_customers_link_reviewed_by
            FOREIGN KEY (link_reviewed_by)
            REFERENCES auth.users(id)
            ON DELETE RESTRICT;
    ELSE
        RAISE NOTICE
            'auth.users not found: reviewer UUID columns have no auth foreign key. Add one when authentication is selected.';
    END IF;
END
$$;

-- ----------------------------------------------------------------------------
-- 10. updated_at and identity triggers
-- ----------------------------------------------------------------------------

CREATE TRIGGER trg_customers_guard_identity
    BEFORE INSERT OR UPDATE ON customers
    FOR EACH ROW EXECUTE FUNCTION guard_customer_identity();

CREATE TRIGGER trg_customers_updated_at
    BEFORE UPDATE ON customers
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER trg_products_updated_at
    BEFORE UPDATE ON products
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER trg_orders_updated_at
    BEFORE UPDATE ON orders
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER trg_order_items_updated_at
    BEFORE UPDATE ON order_items
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER trg_ai_insights_updated_at
    BEFORE UPDATE ON ai_insights
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE TRIGGER trg_communications_updated_at
    BEFORE UPDATE ON communications
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ----------------------------------------------------------------------------
-- 11. Deterministic analytics views
-- ----------------------------------------------------------------------------

-- One row per linked/individual customer and currency. Confirmed guest links
-- roll up to the registered customer; order rows are never moved.
CREATE VIEW v_customer_metrics
WITH (security_invoker = true)
AS
SELECT
    COALESCE(c.linked_customer_id, c.id) AS customer_id,
    o.currency,
    COUNT(*) FILTER (
        WHERE is_revenue_status(o.status)
    ) AS sales_order_count,
    COALESCE(SUM(o.total) FILTER (
        WHERE is_revenue_status(o.status)
    ), 0) AS gross_sales,
    COALESCE(SUM(o.refunded_total) FILTER (
        WHERE is_revenue_status(o.status)
    ), 0) AS refunded_amount,
    COALESCE(SUM(o.net_total) FILTER (
        WHERE is_revenue_status(o.status)
    ), 0) AS net_revenue,
    COUNT(*) FILTER (
        WHERE is_revenue_status(o.status) AND o.refund_state = 'full'
    ) AS fully_refunded_order_count,
    COUNT(*) FILTER (
        WHERE is_revenue_status(o.status) AND o.refund_state = 'partial'
    ) AS partially_refunded_order_count,
    COALESCE(SUM(o.net_total) FILTER (
        WHERE is_revenue_status(o.status)
    ), 0) / NULLIF(COUNT(*) FILTER (
        WHERE is_revenue_status(o.status) AND o.net_total > 0
    ), 0) AS avg_net_order_value,
    MIN(o.woo_created_at) FILTER (
        WHERE is_revenue_status(o.status)
    ) AS first_order_at,
    MAX(o.woo_created_at) FILTER (
        WHERE is_revenue_status(o.status)
    ) AS last_order_at,
    COUNT(*) FILTER (
        WHERE o.status = 'cancelled'
    ) AS cancelled_order_count
FROM orders o
JOIN customers c ON c.id = o.customer_id
GROUP BY COALESCE(c.linked_customer_id, c.id), o.currency;

-- Daily order-level totals. Refunds are attributed to the original order date
-- because individual refund timestamps are not stored in this MVP schema.
CREATE VIEW v_daily_sales
WITH (security_invoker = true)
AS
SELECT
    (o.woo_created_at AT TIME ZONE 'UTC')::date AS order_date_utc,
    o.currency,
    COUNT(*) AS sales_order_count,
    SUM(o.total) AS gross_sales,
    SUM(o.refunded_total) AS refunded_amount,
    SUM(o.net_total) AS net_revenue,
    COUNT(*) FILTER (
        WHERE o.refund_state = 'full'
    ) AS fully_refunded_order_count,
    COUNT(*) FILTER (
        WHERE o.refund_state = 'partial'
    ) AS partially_refunded_order_count
FROM orders o
WHERE is_revenue_status(o.status)
GROUP BY 1, o.currency;

-- Product-level sales are ex-tax line values. Fully refunded orders can be
-- removed at line level. Partial refunds cannot be allocated to products
-- without storing WooCommerce refund line-item details. Lines without a
-- WooCommerce product ID are excluded to avoid combining unrelated custom
-- items into a fake product row.
CREATE VIEW v_product_sales
WITH (security_invoker = true)
AS
SELECT
    oi.woo_product_id,
    o.currency,
    MAX(oi.name) AS product_name,
    COUNT(DISTINCT oi.order_id) AS order_count,
    SUM(oi.quantity) AS units_ordered,
    SUM(oi.line_total) AS gross_line_sales,
    COALESCE(SUM(oi.quantity) FILTER (
        WHERE o.refund_state = 'full'
    ), 0) AS units_in_fully_refunded_orders,
    COALESCE(SUM(oi.line_total) FILTER (
        WHERE o.refund_state = 'full'
    ), 0) AS line_sales_in_fully_refunded_orders,
    SUM(oi.line_total) - COALESCE(SUM(oi.line_total) FILTER (
        WHERE o.refund_state = 'full'
    ), 0) AS net_line_sales_excl_full_refunds,
    COUNT(DISTINCT oi.order_id) FILTER (
        WHERE o.refund_state = 'partial'
    ) AS partially_refunded_order_count,
    COALESCE(SUM(oi.line_total) FILTER (
        WHERE o.refund_state = 'partial'
    ), 0) AS line_sales_in_partially_refunded_orders
FROM order_items oi
JOIN orders o ON o.id = oi.order_id
WHERE is_revenue_status(o.status)
  AND oi.woo_product_id IS NOT NULL
GROUP BY oi.woo_product_id, o.currency;

-- Candidate pairs only. These are suggestions for human review, never
-- automatically linked. Email-only matches are explicitly labelled weaker.
CREATE VIEW v_guest_link_candidates
WITH (security_invoker = true)
AS
SELECT
    g.id AS guest_customer_id,
    r.id AS registered_customer_id,
    r.woo_customer_id AS registered_woo_customer_id,
    CASE
        WHEN make_guest_identity_key(r.email, r.first_name, r.last_name)
             = g.guest_identity_key
        THEN 'email_and_name'
        ELSE 'email_only'
    END AS match_basis,
    (
        SELECT COUNT(*)
        FROM orders o
        WHERE o.customer_id = g.id
    ) AS guest_order_count
FROM customers g
JOIN customers r
  ON r.customer_type = 'registered'
 AND r.email_normalized = g.email_normalized
WHERE g.customer_type = 'guest'
  AND g.linked_customer_id IS NULL
  AND g.link_decision IS NULL
  AND g.email_normalized IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 12. Row Level Security
-- ----------------------------------------------------------------------------
-- No browser-facing policies are created. FastAPI must connect using a
-- server-side database role with the required privileges. Do not expose a
-- service-role key or database password to the frontend.
--
-- Before production, verify the exact Supabase roles, grants, and connection
-- mode in the target project. RLS is not a substitute for backend auth.

ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE products ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE order_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE sync_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_insights ENABLE ROW LEVEL SECURITY;
ALTER TABLE communications ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon;
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM authenticated;
    END IF;
END
$$;

COMMIT;

-- ============================================================================
-- IMPORTANT IMPLEMENTATION NOTES
--
-- 1. Guest handling:
--    Do not use guest_identity_key as a unique identity. It is only a search
--    aid. Create/associate guest profiles conservatively. If uncertain, leave
--    orders unlinked (customer_id NULL) and retain billing snapshots.
--
-- 2. Sync implementation:
--    FastAPI must refresh sync_logs.heartbeat_at periodically. Mark a run
--    abandoned only when status='running' AND heartbeat_at is older than
--    now() - make_interval(secs => lease_seconds). Perform this transition
--    transactionally. The partial unique index prevents overlapping runs for
--    the same entity type.
--
-- 3. Incremental sync:
--    Update watermark_to only after a successful run. Use WooCommerce
--    modified timestamps with a small overlap window to avoid missing updates.
--
-- 4. Refunds:
--    Populate refunded_total from WooCommerce refund records. This MVP stores
--    the aggregate refunded amount, not refund timestamps or refund line items.
--    Product-level partial-refund attribution is therefore unavailable.
--
-- 5. Money:
--    Never sum different currencies together. Order-level totals include tax
--    and shipping; product line sales are ex-tax.
--
-- 6. PII:
--    raw_data and billing fields may contain personal data. Restrict access,
--    minimize raw payload retention, and never send raw customer data to Gemini.
--
-- 7. Guest candidate view:
--    v_guest_link_candidates suggests possible pairs only. A human must review
--    and record link_decision, linked_customer_id, link_reviewed_by, and
--    link_reviewed_at.
--
-- 8. Authentication:
--    The optional foreign keys to auth.users are added only when Supabase Auth
--    exists at migration time. If a different auth provider is selected, add
--    an appropriate reviewer-user table/FK before production.
--
-- 9. One-store assumption:
--    woo_* IDs are unique globally within this database because the MVP
--    supports one WooCommerce store. Multi-store support requires store_id
--    scoping and composite uniqueness on external IDs.
--
-- 10. Deployment:
--     Apply this to a new/empty database first. Do not run over existing tables.
--     Test the migration and views in a development Supabase project before
--     using production data.
-- ============================================================================
