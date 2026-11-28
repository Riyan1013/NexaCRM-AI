# NexaCRM AI — Database Design

**Document status:** Reviewed MVP design  
**Schema file:** `backend/database-schema.sql`  
**Database:** PostgreSQL (Supabase)  
**Schema target:** PostgreSQL 15+  
**Project:** NexaCRM AI — AI-Powered Customer Relationship Management & Intelligence Platform

---

## 1. Purpose

This document describes the database structure used by NexaCRM AI. The database stores customer profiles, WooCommerce products and orders, synchronization history, AI-generated customer insights, and communication drafts requiring human review.

The database supports the current hackathon MVP. It is designed to work with the agreed application architecture:

- **Frontend:** Next.js, TypeScript, and Tailwind CSS
- **Backend:** Python and FastAPI
- **Database:** Supabase PostgreSQL
- **E-commerce source:** WooCommerce REST API v3
- **AI service:** Google Gemini API

The SQL implementation is maintained separately in `backend/database-schema.sql`. That SQL file is the executable schema reference. If this document and the SQL ever differ, the discrepancy must be resolved before applying a migration.

## 2. Database design principles

1. **WooCommerce is the source of truth.** NexaCRM imports WooCommerce data through one-way synchronization. The MVP does not modify WooCommerce records.
2. **One store in the MVP.** WooCommerce external IDs are unique within this database. Multi-store support would require store identifiers and composite uniqueness constraints.
3. **Internal identifiers are stable.** Tables use UUID primary keys; WooCommerce IDs are retained in separate external-ID columns.
4. **Preserve transaction history.** Orders retain billing snapshots and order items retain purchase-time product and price snapshots.
5. **Do not guess customer identity.** Email or name matches can suggest a possible guest-to-registered relationship, but they do not prove identity.
6. **Calculate business metrics deterministically.** PostgreSQL views and backend logic calculate financial metrics. Gemini interprets minimized metrics and proposes explanations or actions; it does not calculate authoritative revenue.
7. **Human review is required.** AI-generated communication drafts are not sent automatically.
8. **Protect personal information.** Customer PII and raw WooCommerce payloads remain in the backend/database and must not be sent to Gemini unnecessarily.

## 3. Entity relationship overview

The database contains seven core tables:

| Table | Responsibility |
|---|---|
| `customers` | Registered WooCommerce customers and guest customer profiles |
| `products` | Imported WooCommerce product catalogue |
| `orders` | Imported WooCommerce orders and purchase-time billing snapshots |
| `order_items` | Product or line-item details belonging to an order |
| `sync_logs` | History and operational state of WooCommerce synchronization |
| `ai_insights` | AI-generated customer and store-level insights |
| `communications` | AI or human message drafts and their review status |

### 3.1 Relationships

- One customer can be associated with many orders.
- One order contains many order items.
- One product can be referenced by many order items.
- One customer can have many customer-level AI insights.
- Store-level AI insights have no customer relationship.
- One customer can have many communication drafts.
- A communication may optionally reference an order and/or an AI insight.
- Synchronization logs are operational records and are not directly linked to a customer, product, or order row.
- A guest customer may have a human-confirmed link to a registered customer. This relationship does not move orders or rewrite order billing snapshots.

```mermaid
erDiagram
    CUSTOMERS ||--o{ ORDERS : places
    ORDERS ||--|{ ORDER_ITEMS : contains
    PRODUCTS o|--o{ ORDER_ITEMS : referenced_by
    CUSTOMERS ||--o{ AI_INSIGHTS : receives
    CUSTOMERS ||--o{ COMMUNICATIONS : has
    ORDERS o|--o{ COMMUNICATIONS : context_for
    AI_INSIGHTS o|--o{ COMMUNICATIONS : informs
    CUSTOMERS o|--o{ CUSTOMERS : guest_link_to
```

## 4. Table specifications

### 4.1 `customers`

Stores registered WooCommerce customer profiles and guest profiles created from order billing information.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `woo_customer_id` | Unique WooCommerce customer ID; NULL for guests |
| `customer_type` | `registered` or `guest` |
| `email` | Email as supplied by WooCommerce |
| `email_normalized` | Generated lowercase, trimmed email lookup value |
| `guest_identity_key` | Generated matching aid based on email and billing name; not unique |
| `first_name`, `last_name`, `phone` | Customer profile details |
| `billing_address`, `shipping_address` | Address snapshots/profile data in JSONB |
| `notes`, `tags`, `email_opt_out` | NexaCRM-owned CRM fields |
| `linked_customer_id` | Optional link from a guest profile to a registered customer |
| `link_decision` | `confirmed` or `rejected` after human review |
| `link_reviewed_by`, `link_reviewed_at` | Reviewer and review timestamp |
| `synced_at` | Last successful import/update time for the profile |

**Identity rules:**

- A registered customer must have a positive `woo_customer_id`.
- A guest profile has no `woo_customer_id`.
- Guest profiles require an email in this MVP design. Orders with no usable billing email can remain unlinked (`orders.customer_id = NULL`) while retaining their billing snapshot.
- `guest_identity_key` is an indexed matching aid, not a unique identity. It must never be used to automatically merge two people.
- Candidate matches are for human review only.
- A guest may be linked only to an existing registered customer.
- Linking does not move orders or alter their billing details.
- `customer_type` is immutable. A guest profile is not converted into a registered profile; it is linked to the registered profile after review.
- WooCommerce sync may update WooCommerce-owned profile fields, but must not overwrite NexaCRM-owned notes, tags, or opt-out preferences.

### 4.2 `products`

Stores products imported from WooCommerce.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `woo_product_id` | Unique WooCommerce product ID |
| `name`, `slug`, `sku` | Product identification |
| `product_type`, `status` | WooCommerce product type and publication status |
| `regular_price`, `price` | Current store-currency prices |
| `stock_status`, `stock_quantity` | Inventory information when available |
| `categories` | Product category data stored as JSONB array |
| `image_url` | Product image URL |
| `woo_created_at`, `woo_modified_at` | WooCommerce timestamps |
| `deleted_at` | Soft-delete marker when a product is no longer available in WooCommerce |
| `raw_data` | Optional last WooCommerce payload |
| `synced_at` | Last synchronization time |

Product prices represent the current WooCommerce store catalogue. They are not used to reconstruct historical order prices; order-item snapshots are authoritative for purchases.

### 4.3 `orders`

Stores WooCommerce orders and purchase-time billing information.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `woo_order_id` | Unique WooCommerce order ID |
| `order_number` | Customer-facing WooCommerce order number |
| `customer_id` | Optional internal customer relationship |
| `woo_customer_id` | Original WooCommerce customer ID, NULL for guest orders |
| `status` | WooCommerce order status; custom statuses are permitted |
| `currency` | Three-letter ISO currency code |
| `total` | Order total including tax and shipping |
| `total_tax`, `shipping_total`, `discount_total` | Order financial components |
| `refunded_total` | Aggregate positive refund amount |
| `net_total` | Generated as `total - refunded_total` |
| `refund_state` | Generated as `none`, `partial`, or `full` |
| `billing_*` | Billing details captured at order time |
| `shipping_address` | Shipping snapshot in JSONB |
| `woo_created_at`, `woo_modified_at` | WooCommerce timestamps |
| `paid_at`, `completed_at` | Payment/completion timestamps when available |
| `raw_data`, `synced_at` | Optional source payload and synchronization time |

**Order rules:**

- `customer_id` may be NULL when the order cannot safely be linked.
- Billing fields remain on the order regardless of customer linking.
- Order currency is stored per order. Analytics must never add amounts across different currencies.
- `refunded_total` must be between zero and `total`.
- A WooCommerce order with status `refunded` must have a fully refunded amount in this MVP's validation model.
- The current schema stores aggregate refunds, not refund timestamps or refund line-item allocations.

### 4.4 `order_items`

Stores the line items belonging to an order.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `order_id` | Parent order |
| `woo_item_id` | WooCommerce line-item ID |
| `product_id` | Optional internal product reference |
| `woo_product_id`, `woo_variation_id` | Original WooCommerce product/variation IDs |
| `sku`, `name` | Purchase-time product identifiers |
| `quantity` | Purchased quantity; must be positive |
| `unit_price` | Unit price snapshot |
| `line_subtotal` | Line amount before discounts, excluding tax |
| `line_total` | Line amount after discounts, excluding tax |
| `line_tax` | Line tax amount |

The `(order_id, woo_item_id)` pair is unique to prevent duplicate line items during repeated synchronization.

The product relationship is optional because a product may not have been imported yet or may later be removed. The purchase-time name, SKU, quantity, and prices remain stored on the order item.

### 4.5 `sync_logs`

Records each WooCommerce synchronization run.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `entity_type` | `customers`, `products`, or `orders` |
| `sync_mode` | `full` or `incremental` |
| `triggered_by` | `manual`, `scheduled`, or `webhook` |
| `status` | `running`, `succeeded`, `partial`, `failed`, or `abandoned` |
| `started_at`, `finished_at` | Run start and completion |
| `heartbeat_at` | Last backend liveness update |
| `lease_seconds` | Maximum permitted heartbeat age before a run may be considered abandoned |
| `modified_after`, `watermark_to` | Incremental synchronization window |
| `pages_fetched`, `records_*` | Synchronization counters |
| `error_message`, `error_details` | Error information |

A partial unique index allows at most one running synchronization per entity type. Different entity types may run independently.

**Backend responsibility:** FastAPI must periodically refresh `heartbeat_at`. A run may be marked abandoned only after its heartbeat lease expires. The transition must be performed transactionally. A long elapsed duration by itself is not sufficient reason to mark a run abandoned.

The incremental watermark must advance only after a successful run. The backend should use a small overlap window when requesting modified records to reduce the chance of missing updates.

### 4.6 `ai_insights`

Stores generated customer-level and store-level insights.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `customer_id` | Customer for customer-level insights; NULL for store overview |
| `insight_type` | Type of insight |
| `title`, `summary` | Human-readable result |
| `recommendations` | JSONB array of recommended actions |
| `priority` | `low`, `medium`, or `high` |
| `status` | `active`, `dismissed`, `actioned`, or `superseded` |
| `metrics_snapshot` | Deterministic, minimized metric inputs |
| `model_name`, `prompt_version` | AI traceability |
| `generated_at` | Generation timestamp |

Supported insight types:

- `customer_summary`
- `purchase_pattern`
- `churn_risk`
- `engagement_recommendation`
- `store_overview`

Store overview insights must not reference an individual customer. Other insight types require a customer reference.

The backend must calculate authoritative financial and behavioral metrics before calling Gemini. Do not send names, emails, phone numbers, addresses, or raw WooCommerce payloads to the AI provider.

### 4.7 `communications`

Stores AI-generated or human-written communication drafts.

**Important fields:**

| Field | Purpose |
|---|---|
| `id` | Internal UUID primary key |
| `customer_id` | Customer associated with the draft |
| `order_id` | Optional related order |
| `insight_id` | Optional related AI insight |
| `channel` | `email`, `sms`, or `whatsapp` |
| `purpose` | Reason for the communication |
| `subject`, `body` | Draft content |
| `status` | `draft`, `approved`, `sent`, `failed`, or `discarded` |
| `generated_by` | `ai` or `human` |
| `reviewed_by`, `reviewed_at` | Human reviewer and review timestamp |
| `sent_at` | Timestamp recorded when a human sends or hands off the message |

The database requires reviewer identity and review time before a communication can be marked `approved` or `sent`.

**MVP limitation:** The database stores drafts and review state only. It does not implement email/SMS/WhatsApp delivery. A `sent` record means a human has sent or handed off the message outside the application; it is not proof of delivery by an integrated provider.

## 5. Key constraints and indexes

The SQL schema defines:

- Primary keys on all seven tables.
- Unique WooCommerce IDs for customers, products, and orders.
- Unique order-item identity within each order.
- Foreign keys for customer/order/product/insight relationships.
- Check constraints for customer types, statuses, currency format, non-negative financial values, positive item quantities, and refund limits.
- Indexes for customer search, order history, product lookup, sync history, and communication/insight retrieval.
- A partial unique index to prevent overlapping sync runs for the same entity type.
- `updated_at` triggers on mutable business tables.

Foreign-key deletion behavior is intentionally conservative where history matters:

- Deleting a customer sets an order's `customer_id` to NULL, preserving the order and billing snapshot.
- Deleting a product sets an order item's `product_id` to NULL, preserving purchase-time line details.
- Deleting an order cascades to its order items.
- Deleting a customer is restricted while communication records reference that customer.
- Deleting a registered customer is restricted while a guest profile is linked to it.

## 6. Analytics views

The schema provides deterministic views for the backend.

### 6.1 `v_customer_metrics`

Returns customer-level order metrics grouped by currency, including:

- Sales order count
- Gross sales
- Refunded amount
- Net revenue
- Fully and partially refunded order counts
- Average net order value
- First and most recent sale order timestamps
- Cancelled order count

Confirmed guest links roll up under the registered customer in this view. Orders are not moved between customer records.

Orders without a linked customer are not included in customer-level metrics. They remain available in order-level and store-level data.

### 6.2 `v_daily_sales`

Returns daily order-level figures grouped by UTC order date and currency:

- Gross sales
- Refunded amount
- Net revenue
- Sales order count
- Fully and partially refunded order counts

Refunds are attributed to the original order date because refund timestamps are not stored in the MVP schema.

### 6.3 `v_product_sales`

Returns product-level, ex-tax line-item sales grouped by WooCommerce product ID and currency.

- Fully refunded orders can be removed from product line totals.
- Partial refunds cannot be allocated to individual products because the MVP stores only an aggregate order refund amount.
- Lines without a WooCommerce product ID are excluded so unrelated custom line items are not combined into a false product row.

Do not compare product-level ex-tax line figures directly with order-level totals, which include tax and shipping.

### 6.4 `v_guest_link_candidates`

Returns possible guest-to-registered customer pairs based on normalized email. It labels stronger email-and-name matches separately from email-only matches.

This view is a review queue only. It does not create or confirm links automatically.

## 7. WooCommerce synchronization strategy

The MVP uses one-way synchronization:

**WooCommerce → FastAPI → Supabase PostgreSQL**

The backend should:

1. Retrieve WooCommerce records through REST API v3 using server-side credentials.
2. Paginate through the source records.
3. Validate and map the WooCommerce payloads.
4. Upsert customers, products, and orders using their WooCommerce external IDs.
5. Upsert order items using `(order_id, woo_item_id)`.
6. Preserve NexaCRM-owned customer fields when refreshing WooCommerce-owned fields.
7. Record counts, errors, timestamps, and watermarks in `sync_logs`.
8. Avoid advancing an incremental watermark when a run fails or is only partially successful unless the retry strategy explicitly accounts for failed records.

WooCommerce API credentials must be stored as backend environment variables. They must never be exposed in frontend code or committed to Git.

## 8. Security and privacy

- Enable Row Level Security on all application tables.
- The current SQL creates no browser-facing RLS policies. Direct browser access through Supabase's Data API is intentionally denied.
- FastAPI must use a server-side database role with only the privileges required by the application. Verify the actual Supabase role and connection configuration before deployment.
- Never expose a database password or Supabase service-role key to the frontend.
- Validate authenticated user identity in FastAPI. Never trust `reviewed_by` or `link_reviewed_by` values supplied directly by the browser.
- The SQL adds reviewer foreign keys to `auth.users` only if that table exists when the migration runs. If another authentication provider is selected, add a suitable reviewer-user relationship before production.
- `raw_data`, billing fields, and contact fields may contain personal information. Minimize raw payload retention and restrict access.
- Do not send raw customer PII to Gemini. Send only the minimum anonymized or aggregated metrics required for the requested insight.

## 9. Technology mapping

| Layer | Technology | Responsibility |
|---|---|---|
| Frontend | Next.js + TypeScript + Tailwind CSS | Dashboard, customer/order views, insight presentation, draft review |
| Backend | Python + FastAPI | Authentication, WooCommerce API, sync orchestration, business logic, analytics, Gemini integration |
| Database | Supabase PostgreSQL | Persistent CRM data, constraints, indexes, and analytics views |
| E-commerce | WooCommerce REST API v3 | Source data for customers, products, and orders |
| AI | Google Gemini API | Interpret minimized metrics and generate recommendations/drafts |

The frontend must call FastAPI for application data. It must not call WooCommerce or Gemini with secret credentials directly.

## 10. MVP limitations and future considerations

The current schema intentionally keeps the MVP small. Known limitations:

1. **Single store:** External WooCommerce IDs are unique globally. Multi-store support requires a store table or store identifier and composite unique constraints.
2. **Guest identity:** Guest matches are suggestions only. Human review is required. Orders without a usable billing email may remain unlinked.
3. **Refund detail:** Refund totals are stored at order level. Refund timestamps and product-level refund allocations are not available.
4. **Product analytics:** Partial refunds cannot be accurately attributed to individual products.
5. **Communication delivery:** Drafting and review are supported; automated delivery is not implemented.
6. **Authentication:** The final authentication provider and role model must be implemented and verified.
7. **Sync execution:** Heartbeat refresh, stale-run recovery, retries, and incremental watermark handling must be implemented in FastAPI.
8. **Currency:** Analytics are grouped by currency; no currency conversion is performed by the database.
9. **Guest profile creation:** The backend must define a conservative creation/deduplication policy and must not use email/name equality as automatic proof of identity.

Future extensions may include refund line-item storage, webhook processing, multi-store support, a dedicated audit log, and communication-provider integration. These are not required for the current MVP schema.

## 11. Testing requirements before deployment

The migration must be tested in a development Supabase project before any production use.

### 11.1 Schema and constraint tests

- All seven tables and four views can be created.
- WooCommerce external IDs reject duplicates.
- Guest identity keys are not unique.
- Registered and guest customer type/ID combinations are validated.
- A confirmed guest link requires a target, reviewer, and review timestamp.
- A guest cannot link to another guest or itself.
- Order refunds cannot be negative or exceed the order total.
- A fully refunded status requires a full refund amount.
- Order-item quantity must be positive.
- Order-item monetary values cannot be negative.
- Duplicate WooCommerce line items within one order are rejected.
- Only one running sync per entity type is allowed.

### 11.2 Data and analytics tests

- Re-importing the same WooCommerce record updates rather than duplicates it.
- Guest orders retain billing snapshots when not linked.
- Confirmed guest links roll up correctly in customer metrics.
- Cancelled orders are excluded from revenue calculations.
- Gross sales, refunds, and net revenue reconcile by currency.
- Fully refunded orders contribute zero net revenue.
- Partial refunds are not falsely allocated to products.
- Product lines with no WooCommerce product ID do not appear in product-level aggregation.

### 11.3 Security tests

- Browser-facing `anon` and `authenticated` roles cannot access protected tables through the Data API under the intended configuration.
- FastAPI can access only through its server-side database credentials.
- Reviewer IDs are derived from verified authentication, not trusted from request bodies.
- No secrets are present in frontend environment variables or Git history.

## 12. Deployment notes

1. Create or select a development Supabase project.
2. Review `backend/database-schema.sql` and this document together.
3. Apply the SQL to a new/empty development database.
4. Verify that all tables, constraints, indexes, triggers, and views exist.
5. Run schema, data, analytics, and security tests.
6. Configure FastAPI database access using server-side environment variables.
7. Only after successful development validation should the migration be considered for the target deployment environment.

**Do not run this initial schema script repeatedly or over existing tables.** It is intended for a new/empty database. Existing databases require a deliberate versioned migration.

---

**End of document**
