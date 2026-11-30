# NexaCRM AI — AI Backend Architecture & Implementation Plan

| | |
|---|---|
| **Status** | Planning only. No code, files, packages or tests were touched. |
| **Date** | 30 November 2026 |
| **Basis** | The backend technical handoff report you supplied (marks: [V] verified, [P] partial, [N] not implemented, [?] unknown), plus the sync-router work delivered earlier in this project. |
| **Audience** | You, and an AI coding assistant (GLM 5.3) implementing phase by phase. |

**How to read this.** Every statement about existing code comes from the report. Items the report marks [P] or [?] are collected in **Phase 0** and must be verified by reading the named files before the dependent design is coded. Defaults are given for every open decision (Section 3) so implementation is never blocked, but **you should approve or change them first**.

---

## 1. Executive overview

### 1.1 Architecture in one picture

```
 Next.js (server-side proxy attaches operator key)
        │
        ▼
 FastAPI  /api/v1/ai/*   (routers → services → repositories → existing models/views)
        │
        ├── Deterministic layer (Python, no Gemini, no key needed)
        │     segmentation.py ── cohort stats ── RFM, lifecycle, flags, at-risk reasons
        │     metrics.py / catalog.py ── fixed, parameterised, read-only metric functions
        │     reads: v_customer_metrics, v_daily_sales, v_product_sales, v_guest_link_candidates,
        │            plus a few new fixed SQLAlchemy queries (all filtered by is_revenue_status)
        │
        ├── Trust boundary (redaction.py)
        │     builds PII-free "facts" payloads, aliases, PII scanners
        │
        ├── Gemini layer (gemini_client.py)   ← only component that talks to Google
        │     structured JSON out, timeouts, bounded retries, model fallback, concurrency cap
        │
        ├── Verification layer (validation.py)
        │     schema check, enum check, numbers-must-come-from-facts, PII scan, deterministic fallback
        │
        └── Persistence: ai_insights, communications (existing tables, no migration in MVP)
```

### 1.2 The five principles that drive every design choice

1. **Python decides, Gemini explains.** Every number, flag and segment is computed in Python from the existing views. Gemini receives those verified facts and returns wording and recommendations only.
2. **Facts and data travel separately.** Gemini gets a PII-free `facts` object (aliases, aggregates). The HTTP response to your frontend may add a separate `data` object with real internal IDs. Real names, emails, phones and addresses never enter a prompt.
3. **Closed vocabularies.** Business questions map to a fixed catalog of metric functions; recommendations map to a fixed playbook of action keys; communication purposes map to a fixed list. No arbitrary SQL, no free-form actions.
4. **Verify, then fall back.** Gemini output is checked (schema, enums, numbers, PII). One repair attempt, then a deterministic template answer. The user never receives unverified numbers.
5. **Fail closed, human in the loop.** AI is off unless `AI_ENABLED=true`; mutating AI endpoints require the existing temporary operator key; nothing is ever sent automatically.

---

## 2. Implementation gaps (from the report) and report corrections

### 2.1 What exists and what is missing

| Area | Existing (per report) | Gap to close |
|---|---|---|
| Gemini SDK | `google-genai==3.6.1` pinned, never imported [V] | Client wrapper, errors, retries, fallback, usage logging |
| Gemini settings | `gemini_api_key: SecretStr` [V] | `GEMINI_MODEL`, fallback, timeout, retries, output cap, `AI_ENABLED`, budgets, reviewer id, primary currency |
| AI endpoints / services / prompts / validators | None [V] | All of Sections 5–8 |
| `ai_insights` / `communications` tables and models | Exist, unused [V] | Repositories, services, status transitions |
| Analytics views | Four views and Pydantic schemas [V], bodies [P] | Verify guest/anchor semantics (Phase 0) |
| Repositories | Customers, orders, products, analytics, sync_logs [P] | Add three new repos (metrics, insights, communications) |
| Auth | None. `X-Sync-API-Key` guards sync only [V] | Reuse that mechanism for AI mutations; document limits |
| Tests | unittest-style, `TestClient`, patch at router import site, no network [V] | AI tests with a fake Gemini client |
| Frontend AI page | Placeholder [V] | Out of backend scope; contracts in §8 |
| Insight types | five fixed values incl. `churn_risk`, `store_overview` [V] | No type for analyst answers (decision D2) |
| Sync-key setting | Added to `config.py` by the sync-router delivery | `.env.example` still lacks `NEXACRM_SYNC_API_KEY` (report §11) — add it |

### 2.2 Issues the report surfaces that the plan accounts for

| # | Finding | Consequence in this plan |
|---|---|---|
| F1 | `v_customer_metrics.last_order_at` is based on order placement and includes revenue-status orders that were later fully refunded (verify) | Recency can be inflated by a refunded order. Accepted for MVP; mitigated by the `no_net_value` status and documented as limitation L1. |
| F2 | Metrics are one row **per currency** | Frequency/recency combine currencies; monetary scoring uses one **primary currency**. Never sum across currencies. |
| F3 | Guest handling in `v_customer_metrics` is [?] | Phase 0 reads the view. Plan assumes guests with an email appear as their own profile and confirmed links roll up under the registered customer; anonymous guest orders do not appear. |
| F4 | `ai_insights.customer_id` is `ON DELETE SET NULL`, but the scope check forces a customer id for every non-store type | Deleting a customer that has insights would fail the check. Customers are not deleted by sync, so low risk. Flagged in Phase 0 and in §12. |
| F5 | `reviewed_by` has no foreign key and no auth source | Interim configured reviewer id; attribution is weak and must be labelled so. Phase 0 confirms the deployed database has **no** FK to `auth.users` (an FK would reject a made-up id). |
| F6 | `non_finite_failure.txt` suggests a NaN/Infinity decimal incident | Validation rejects non-finite `Decimal`s before anything is serialised or sent. |
| F7 | `test_api_contract.py` probably lists routes/tags | Adding AI routes may break it. Update it in Phase 1. |
| F8 | Decimal JSON format is [?] | Facts carry money as strings plus a `display` string; decide once in Phase 0. |
| F9 | Report was generated by another model | Treat every unverified item skeptically; Phase 0 exists for that. |

---

## 3. Decisions (defaults used by this plan)

Please approve or change these before Phase 1. Each has a default so work can start.

| ID | Decision | Default | Alternative |
|---|---|---|---|
| D1 | Protection of AI endpoints | `POST`/`PATCH` (Gemini spend, state changes) require the existing `X-Sync-API-Key` dependency; deterministic `GET` endpoints stay open like existing read APIs | Protect all `/ai` routes; or a separate AI key |
| D2 | Analyst answers persistence | **Not persisted** in MVP (short in-process cache only) | Migration adding a `business_analysis` insight type |
| D3 | Reviewer identity | `AI_REVIEWER_ID` (UUID) from settings; if unset, approval returns 503 | Wait for real auth |
| D4 | Guests and marketing | Guests may receive order-related drafts only; promotional/win-back drafts blocked | Allow with explicit setting |
| D5 | Primary currency | `AI_PRIMARY_CURRENCY`, else the currency with the most sales orders store-wide | Require the setting |
| D6 | Thresholds | As in §4 (30-day inactivity, R/F/M bands, at-risk rules) | Tune later in `constants.py` only |
| D7 | "Dormant" | Informational flag at > 90 days since last order; ends the at-risk window | Remove |
| D8 | Model | `gemini-3.8-flash`, fallback `gemini-3.5-flash-lite` (§5.1), configurable | Verify against your key first |
| D9 | Schema | **No migration** in MVP; fingerprint stored in `metrics_snapshot` JSON | Add `input_fingerprint`, `source`, new type later |
| D10 | Time basis | UTC everywhere, `as_of` injected | Store timezone |
| D11 | Segment list contents | First/last name, type, opt-out flag, country; **no email or phone** | IDs only |
| D12 | Sampling parameters | Never send `temperature`/`top_p`/`top_k` | — |
| D13 | Drafts | Name inserted by backend after generation; stored `body` contains the real first name | Store placeholders |

---

## 4. Business rules and formulas (Phase 1 contract)

All rules live in one module, `services/ai/constants.py`, and the pure functions in `segmentation.py` take `as_of` as a parameter.

### 4.1 Inputs per customer

From `v_customer_metrics` (canonical customer id, so confirmed guest links already roll up — verify in Phase 0), combined across currencies:

- `net_orders = Σ sales_order_count − Σ fully_refunded_order_count`
- `first_order_at = min`, `last_order_at = max`
- `days_since_last_order = floor((as_of − last_order_at) / 1 day)`, never negative
- Primary-currency values: `gross_sales`, `refunded_amount`, `net_revenue`, `avg_net_order_value`
- `cancelled_order_count`, `partially_refunded_order_count`, `fully_refunded_order_count` (summed)

### 4.2 Double-counting rules

- Money only from the views, which already filter `is_revenue_status` (processing, completed, refunded) and use `net_total`. **Cancelled, failed, pending, on-hold and draft orders are never revenue**; cancellations are visible only as `cancelled_order_count`.
- Fully refunded orders stay in gross but net to zero. They do not count toward `net_orders`.
- Any **new** SQL in this work must (a) call `is_revenue_status(orders.status)`, (b) use `net_total`/`refunded_total`, (c) group by currency. Add a reconciliation test: the sum of every new aggregate over "all time" must equal the corresponding `v_daily_sales` sum.
- Never convert or add currencies.

### 4.3 Lifecycle status (mutually exclusive)

| Status | Rule |
|---|---|
| `no_purchase` | No metrics row, or `sales_order_count = 0` (for example only cancelled orders) |
| `no_net_value` | Has sales orders but `net_orders = 0` (everything fully refunded) |
| `active` | `net_orders ≥ 1` and `days_since_last_order ≤ 30` |
| `inactive` | `net_orders ≥ 1` and `days_since_last_order > 30` (day 30 is active; day 31 is inactive) |

### 4.4 Flags (not exclusive; only for `active`/`inactive`)

- `new_customer`: `net_orders = 1` and `days_since_last_order ≤ 30`
- `returning`: `net_orders ≥ 2`
- `high_value`: `M ≥ 4` and `net_orders ≥ 2`
- `dormant`: `days_since_last_order > 90`
- `at_risk`: see 4.6

### 4.5 RFM-style scoring (1 = worst, 5 = best)

**Recency** (days): 0–14 → 5; 15–30 → 4; 31–60 → 3; 61–120 → 2; > 120 → 1.
**Frequency** (`net_orders`): 1 → 1; 2 → 2; 3 → 3; 4–5 → 4; ≥ 6 → 5.
**Monetary** (primary-currency `net_revenue`, compared with the cohort of customers who have `net_revenue > 0` in that currency). Fixed bands for R and F avoid meaningless quintiles on small data; only M adapts to cohort size:

| Cohort size n | Method |
|---|---|
| n ≥ 20 | Percentile `p = (count below + 0.5 × count equal) / n`. `p ≥ 0.90` → 5; `≥ 0.70` → 4; `≥ 0.30` → 3; `≥ 0.10` → 2; else 1 |
| 5 ≤ n < 20 | Ratio to the cohort median. `≥ 3` → 5; `≥ 1.5` → 4; `≥ 0.75` → 3; `≥ 0.35` → 2; else 1 |
| n < 5 | M = 3 for everyone and `m_low_confidence = true`; `high_value` is therefore false |

Customers with no primary-currency revenue get `M = null` and are never `high_value`. `rfm_score` is the string `R{r}F{f}M{m}`; `rfm_total = r + f + m`.

### 4.6 At-risk: how it differs from inactive

- **Inactive is a fact** about elapsed time (> 30 days).
- **At-risk is a rule-based warning**, not a prediction, and can apply to active customers too. It is labelled "rule-based" everywhere, including when stored under the existing `churn_risk` insight type.

A customer is `at_risk` only if `net_orders ≥ 1`, `net_revenue > 0` and `days_since_last_order ≤ 90`, and at least one reason holds:

| Reason code | Rule |
|---|---|
| `lapsing_loyal` | `net_orders ≥ 2` and `31 ≤ days_since_last_order ≤ 90` |
| `cadence_overdue` | `net_orders ≥ 3`, `avg_interval = (last − first in days) / (sales_order_count − 1) > 0`, `days_since_last_order ≥ 1.5 × avg_interval` and `≥ 14` |
| `refund_friction` | `refunded_amount / gross_sales ≥ 0.30` (primary currency, gross > 0), **or** `cancelled_order_count ≥ 2`, **or** `fully + partially refunded orders ≥ 2` |

`risk_level`: **high** if two or more reasons, or `high_value` with one reason; otherwise **medium**. The stored `ai_insights.priority` is derived from this by Python (high/medium), never chosen by Gemini.

### 4.7 Worked test vectors (`as_of = 2026-11-30T00:00:00Z`, primary currency INR)

| # | Customer | Inputs | Expected |
|---|---|---|---|
| 1 | Loyal active | 6 orders, 0 full refunds, first 2026-05-01, last 2026-11-25 (d = 5) | `active`, `returning`, R5 F5, not at-risk (avg interval 41.6 days, 1.5× = 62.4 > 5) |
| 2 | Lapsing loyal | 3 orders, first 2026-07-01, last 2026-10-10 (d = 51) | `inactive`, `returning`, R3 F3, `at_risk` = [`lapsing_loyal`], medium (avg interval 50.5, 1.5× = 75.75 > 51 so no cadence flag) |
| 3 | Active but overdue | 4 orders, first 2026-10-25, last 2026-11-10 (d = 20) | `active`, `at_risk` = [`cadence_overdue`] (avg 5.33, 1.5× = 8 ≤ 20, d ≥ 14) |
| 4 | Inactive one-timer | 1 order, last 2026-09-15 (d = 76) | `inactive`, not returning, not at-risk |
| 5 | All refunded | 2 orders, 2 fully refunded | `no_net_value`, no flags |
| 6 | Only cancelled | `sales_order_count = 0`, cancelled 2 | `no_purchase` |
| 7 | Refund friction | 2 orders, gross 10000, refunded 3500, last 2026-11-20 | `active`, `at_risk` = [`refund_friction`] (35%) |
| 8 | Dormant | 3 orders, last 2026-04-01 (d = 243) | `inactive`, `dormant`, not at-risk (> 90 days) |
| B1 | Boundary | last order exactly 30 days before `as_of` / 31 days before | `active` / `inactive` |

Monetary vectors: cohort net revenues `[100…1000 step 100]` (n = 10, median 550) → M = `[1,2,2,2,3,3,3,3,4,4]`. Cohort `1…20` (n = 20) → M = 1 for values 1–2, 2 for 3–6, 3 for 7–14, 4 for 15–18, 5 for 19–20. Cohort of 3 → all M = 3 with low confidence.

### 4.8 Guests

- A guest profile is its own customer. Guests with the same email or name are **never** merged by AI code.
- Confirmed links (`linked_customer_id`) roll up through the view; AI code does not re-implement linking.
- Guests carry `customer_type = "guest"` in every payload and response. `v_guest_link_candidates` is surfaced only as a count in the segment summary (a data-quality hint), never used to merge.
- Per D4, guests get order-related drafts only.

### 4.9 Known limitations to document

- **L1** Recency may count a later fully refunded order as activity (fix later with a `last_net_order_at` view column).
- **L2** Product-level refunds are not attributable for partial refunds; product facts use the view's "excluding full refunds" column and say so.
- **L3** Single store, UTC days, no currency conversion.
- **L4** At-risk is a rule, not a model.

---

## 5. Gemini integration

### 5.1 Model strategy (verified 30 Nov 2026; confidence medium)

- **Default `GEMINI_MODEL=gemini-3.8-flash`.** Google's deprecations page lists it (released 2 September 2026) with no shutdown date announced.
- **Fallback `GEMINI_FALLBACK_MODEL=gemini-3.5-flash-lite`**, the budget Flash tier. Last-resort candidate: `gemini-2.5-flash-lite`, which a 10 November article says is not being deprecated.
- **Do not use `gemini-2.5-flash`.** An article citing Google's page says it retires on 1 December 2026 and is auto-routed to `gemini-3.5-flash-lite` at that model's price. An older snapshot of the official page showed no date, so sources conflict; treat it as retiring tomorrow.
- Avoid `-preview` IDs and `*-latest` aliases (silent behaviour drift). Use explicit IDs.
- **Do not send `temperature`, `top_p` or `top_k`**: the same article says they are ignored on 3.6 Flash / 3.5 Flash-Lite and later, with future models expected to return HTTP 400. Determinism must come from schema plus validation, never from sampling settings.
- Prefer the lowest reasoning level the model supports (cost and latency). The parameter name must be read from the installed SDK, not guessed.
- Free-tier access: Flash and Flash-Lite are callable through AI Studio without a card, but quotas are changing and third-party figures disagree. **Check the limits in your AI Studio account.**
- **Verify in Phase 2, step 1:** list models available to your key and run one smoke call. If `gemini-3.8-flash` is not available on your free tier, use the fallback as primary and update the defaults.
- **Privacy:** Google's terms for unpaid Gemini use allow content to be used to improve products and reviewed by humans. The PII ban is therefore absolute, and demos should use synthetic store data.

### 5.2 Client contract (`services/ai/gemini_client.py`)

One thin wrapper; no agent framework. Inputs: system instruction, a JSON-serialisable facts object, a Pydantic response model, and a purpose label. Output: parsed model, `model_used`, token counts, latency, attempts.

- Async calls through the SDK's async interface; **read the installed `google-genai` signatures before coding** (structured-output parameters, timeout handling, async close).
- Structured output: JSON mime type plus the Pydantic schema, then re-validate with Pydantic anyway.
- **Timeouts:** per call `GEMINI_TIMEOUT_SECONDS` (default 20) and an outer `asyncio.timeout` per endpoint (45 s insight/draft, 60 s analyst, which makes two calls).
- **Retries** (`tenacity`, already pinned): up to `GEMINI_MAX_RETRIES` (default 2) on 429, 5xx and timeouts, exponential backoff with jitter, bounded by the outer deadline. No retry on 400, 401/403 or safety blocks.
- **Model fallback:** if the primary fails with model-not-found / not-permitted / deprecated, try the fallback once, log a warning with the type only, and report the model actually used.
- **Concurrency/budget:** `asyncio.Semaphore(AI_MAX_CONCURRENCY=2)` and an in-process daily call counter (`AI_DAILY_CALL_BUDGET`). Counters reset on restart (acceptable on Render free; Google's own 429 is the real limit).
- **Errors** in `services/ai/errors.py`: `AIDisabled`, `AINotConfigured`, `AIBudgetExhausted`, `AIRateLimited`, `AITimeout`, `AIUnavailable`, `AIModelUnavailable`, `AIBlocked`, `AIInvalidResponse`. No raw SDK text ever reaches responses or logs.
- **Logging:** purpose, model, prompt version, attempt count, latency, token counts, outcome class. Never prompts, responses, facts or the key.
- The API key comes only from `settings.gemini_api_key.get_secret_value()`; the client is created lazily behind a FastAPI dependency so tests can override it with a fake.

---

## 6. Prompts, validation and privacy

### 6.1 Prompt design (`services/ai/prompts/`)

Python modules (not `.txt` files, which complicate packaging on Render), each exposing `PROMPT_VERSION`, a system instruction and a builder:
`customer_insight_v1`, `store_overview_v1`, `analyst_router_v1`, `analyst_answer_v1`, `draft_v1`.

Every prompt states: use only the supplied facts; copy numbers exactly; no personal data; the recommended action must be one of the listed `action_key` values; say "insufficient data" rather than guess; output only the schema.

### 6.2 What may be sent to Gemini (redaction contract)

**Allowed:** request-scoped alias (`"C1"`), `customer_type`, lifecycle status, flags, RFM scores, counts, money (with currency), `days_since_last_order`, tenure and average interval in days, refund rate, at-risk reason codes, up to three purchased product names with units, period tokens, the human-entered offer text (scanned).
**Never sent:** names, email, phone, addresses, postcode/city, order numbers, WooCommerce IDs, UUIDs, `notes`, `tags`, `raw_data`, absolute timestamps (use relative days), anything from `billing_*`.
**Analyst questions** are user text: scan for email/phone patterns and **reject** (400, `pii_in_question`) rather than redact; per-person questions are answered only by the customer endpoints by UUID.

### 6.3 Output validation pipeline (`services/ai/validation.py`)

1. Pydantic schema and size limits.
2. Closed vocabularies: `action_key`, `channel`, `timing`, `purpose`, segment names.
3. **Numbers:** extract every number from the text (digits, decimals, thousands separators, currency symbols, percentages). Each must match an allowed value derived from the facts (formatted at 0, 1 and 2 decimals, as a percentage, or a whitelisted constant such as 30 or 90). Unknown numbers fail. Non-finite decimals are rejected at the input boundary (F6).
4. **PII scan:** email/phone patterns, and the customer's own name tokens (loaded server-side) must not appear.
5. **Drafts only:** no URLs, no unreplaced placeholders, no currency/percent/"free"/coupon-like text unless it appears in the human-supplied offer text.
6. On failure: one repair call with validation errors (no data echoed). On second failure: **deterministic fallback** text built from templates, stored with `model_name = "deterministic"` and flagged `source: "deterministic_fallback"`.

---

## 7. Persistence and caching

### 7.1 `ai_insights` mapping (no schema change)

| Column | Value |
|---|---|
| `customer_id` | Customer UUID (store overview: NULL, as the scope check requires) |
| `insight_type` | `customer_summary` (default), `churn_risk` (only for at-risk or inactive customers, summary states "rule-based"), `store_overview`. `purchase_pattern` and `engagement_recommendation` are reserved, not implemented |
| `title`, `summary` | Gemini text, validated |
| `recommendations` | Array of `{action_key, title, rationale, channel, timing, supporting_metrics[]}`; `action_key` ∈ `win_back_message`, `loyalty_thanks`, `replenishment_reminder`, `refund_follow_up`, `feedback_request`, `vip_recognition`, `reactivation_check_in`, `promotion` (needs a human offer), `no_action` |
| `priority` | Derived by Python from `risk_level` (high/medium), NULL otherwise |
| `status` | `active`; older rows become `superseded` |
| `metrics_snapshot` | `{schema_version, fingerprint, as_of, data_freshness, source, facts}` where `facts` is exactly the redacted payload (PII-free by construction) |
| `model_name` | Model actually used, or `deterministic` |
| `prompt_version` | e.g. `customer_insight_v1` |

### 7.2 Fingerprint, duplicates and staleness

- `fingerprint = sha256(canonical JSON of {facts without absolute dates, lifecycle_status, flags, rfm, risk reasons, days_since_bucket, prompt_version, insight_type})`. Day counts enter only as buckets (0–7, 8–30, 31–60, 61–90, 91–180, 180+) so an insight is not invalidated every day.
- **Lookup:** active insight with the same `customer_id`, `insight_type`, `prompt_version` and `metrics_snapshot->>'fingerprint'` is returned as a cache hit with **no Gemini call**.
- **Invalidation after WooCommerce sync is automatic:** changed orders change the facts, so the fingerprint no longer matches. No sync hooks and no background jobs.
- **Write path:** call Gemini outside any transaction; then in one transaction take `pg_advisory_xact_lock` on a hash of (customer, type), re-check the fingerprint, mark prior active rows `superseded`, insert the new row, commit. Double clicks therefore never create duplicate active rows.
- **Freshness warning:** read the latest finished run per entity from `sync_logs`. If the latest orders or customers run is `running`, `partial`, `failed` or `abandoned`, return `warnings: ["data_may_be_incomplete"]`. Stale-looking answers are labelled, not blocked.

### 7.3 `communications` mapping

`status='draft'`, `generated_by='ai'`, `channel` (default email), `purpose` from a fixed list (`win_back`, `loyalty_thanks`, `replenishment_reminder`, `refund_follow_up`, `feedback_request`, `vip_recognition`, `promotion`, `order_follow_up`; enforced at the API since the column is free text), `insight_id` and `order_id` when relevant. The backend inserts the customer's first name after validation (D13).

**State machine (server-enforced):**

| From | Action | To | Rules |
|---|---|---|---|
| draft | edit | draft | body/subject change |
| approved | edit | **draft** | review fields cleared (approval is void once text changes) |
| draft | approve | approved | sets `reviewed_by` = configured reviewer, `reviewed_at`; re-runs lint and opt-out check |
| draft/approved | discard | discarded | |
| approved | mark-sent | sent | sets `sent_at`; **records that a human sent it outside the system**; no delivery code exists |

**Eligibility at draft creation and again at approve/mark-sent:** customer exists; `email_opt_out = false` (409 `customer_opted_out`); email present for email channel (not exposed); guests per D4 (409 `guest_marketing_blocked`); `promotion` requires `offer_text`; at most one open `draft` per (customer, purpose) (the existing one is returned); 7-day cool-down for `win_back` after the last draft or sent message. Self-approval cannot be prevented without real identities; this limitation is documented (F5).

---

## 8. API contracts (all under `/api/v1`)

Error body everywhere: `{"detail": "...", "error_code": "..."}` (same shape as the sync router). Status mapping: not configured/disabled → 503; operator key missing/wrong → 401; own budget exhausted → 429 `ai_budget_exhausted`; Google rate limit → 503 + `Retry-After`; timeout → 504; invalid Gemini output after repair and fallback failure → 502; PII in question → 400; unknown customer → 404; eligibility conflicts → 409; validation → 422.

### 8.1 Endpoint table

| Phase | Method and path | Purpose | Gemini | Key |
|---|---|---|---|---|
| 1 | `GET /ai/segments/summary` | Counts per lifecycle/flag/risk, thresholds, cohort stats, freshness | no | no |
| 1 | `GET /ai/segments/customers` | Filterable, paginated list (filters: `lifecycle_status`, `flag`, `risk_level`, `customer_type`; sort by net revenue/RFM/recency; page size ≤ 100) | no | no |
| 1 | `GET /ai/customers/{id}/profile` | Deterministic profile, RFM, reasons | no | no |
| 2 | `GET /ai/status` | Enabled flag, configured model, availability (cached 10 min), budget remaining, last freshness. Never the key | no | no |
| 3 | `POST /ai/customers/{id}/insights` | Generate or return cached insight. Body `{insight_type?, force_refresh?}` | yes | yes |
| 3 | `GET /ai/customers/{id}/insights` | List a customer's insights | no | no |
| 3 | `PATCH /ai/insights/{id}` | Set status `dismissed`/`actioned` | no | yes |
| 3 | `POST /ai/store/overview` | Store-level insight (counts and 30-day vs previous-30-day sales) | yes | yes |
| 4 | `GET /ai/analyst/catalog` | Supported questions/intents | no | no |
| 4 | `POST /ai/analyst/query` | Natural-language question | yes (2 calls) | yes |
| 5 | `POST /ai/communications/drafts` | Create a draft | yes | yes |
| 5 | `GET /ai/communications`, `GET /ai/communications/{id}` | List (filter by status/customer), detail | no | no |
| 5 | `PATCH /ai/communications/{id}` | Edit subject/body | no | yes |
| 5 | `POST /ai/communications/{id}/approve`, `/discard`, `/mark-sent` | State transitions | no | yes |

There is **no send endpoint and no SQL endpoint**.

### 8.2 Representative examples

**`GET /ai/segments/customers?lifecycle_status=inactive&flag=at_risk`** (item)

```json
{
  "customer_id": "…uuid…", "customer_type": "registered",
  "first_name": "…", "last_name": "…", "country": "IN", "email_opt_out": false,
  "lifecycle_status": "inactive",
  "flags": ["returning", "at_risk"],
  "at_risk_reasons": ["lapsing_loyal"], "risk_level": "medium",
  "rfm": {"r": 3, "f": 3, "m": 3, "score": "R3F3M3", "total": 9, "m_low_confidence": false},
  "metrics": {"currency": "INR", "net_orders": 3, "gross_sales": "4500.0000",
              "refunded_amount": "0.0000", "net_revenue": "4500.0000",
              "days_since_last_order": 51, "avg_days_between_orders": 50.5}
}
```

**`POST /ai/customers/{id}/insights`** response

```json
{
  "insight": {"id": "…", "insight_type": "churn_risk", "status": "active", "priority": "medium",
              "title": "Previously regular buyer has gone quiet",
              "summary": "…uses only verified figures…",
              "recommendations": [{"action_key": "reactivation_check_in", "title": "…",
                                   "rationale": "…", "channel": "email", "timing": "this_week",
                                   "supporting_metrics": ["days_since_last_order", "net_orders"]}],
              "model_name": "gemini-3.8-flash", "prompt_version": "customer_insight_v1",
              "generated_at": "2026-11-30T10:00:00Z"},
  "source": "gemini", "cache_hit": false,
  "data_freshness": {"orders_synced_at": "…", "status": "succeeded"},
  "warnings": []
}
```

**`POST /ai/analyst/query`**

```json
// request
{"question": "Which products brought the most revenue in the last 30 days?"}
// response
{"status": "answered",
 "answer": "…",
 "key_points": ["…"],
 "recommendations": [{"action_key": "…", "rationale": "…"}],
 "facts_used": [{"key": "top_products[0].line_sales", "label": "…", "value": "…", "currency": "INR", "period": "last_30_days"}],
 "data": {"top_products": [{"woo_product_id": 101, "name": "…", "units": 12, "line_sales": "…"}]},
 "source": "gemini", "model_name": "…", "warnings": ["partial_refunds_not_attributed_to_products"],
 "cache_hit": false}
// unsupported question: HTTP 200 {"status": "unsupported", "supported_topics": [...]}
```

**`POST /ai/communications/drafts`**

```json
// request
{"customer_id": "…", "purpose": "win_back", "channel": "email", "tone": "friendly"}
// response
{"id": "…", "status": "draft", "generated_by": "ai", "channel": "email",
 "purpose": "win_back", "subject": "…", "body": "…", "insight_id": null,
 "warnings": [], "source": "gemini"}
```

### 8.3 Business Analyst design: fixed tools, not free-form function calling

**Decision:** two-step structured routing instead of native Gemini function calling.

1. **Router call:** Gemini receives the question and the catalog (names and parameter schemas only) and returns `{"intents":[{"name": <enum>, "params": {...}}], "unsupported_reason": null}`, at most three intents. Periods are tokens (`today`, `yesterday`, `last_7_days`, `last_30_days`, `last_90_days`, `this_month`, `last_month`, `this_year`, `all_time`); **Python resolves the dates**. Parameters are re-validated per intent with Pydantic; anything off-catalog becomes `unsupported`.
2. **Execution:** Python runs the fixed functions (read-only, parameterised SQLAlchemy over the views or new fixed queries).
3. **Answer call:** Gemini explains only the returned facts; validation as in §6.3.

*Why:* two predictable calls (cost and free-tier friendly), no multi-turn tool loop, no dependence on SDK function-calling behaviour in a version we have not read, simple to fake in tests. The safety property is the same as function calling: Gemini can only select from an allow-list.

**Catalog (`services/ai/catalog.py`)**

| Intent | Parameters | Source |
|---|---|---|
| `sales_summary` | period, currency? | `v_daily_sales` |
| `sales_trend` | period, granularity (day/week/month) | `v_daily_sales` |
| `period_comparison` | period (vs the previous equal period) | two summaries |
| `top_products` | period, by (units/line_sales), limit ≤ 10 | `v_product_sales` for all-time; new fixed query (order items × orders, `is_revenue_status`) for periods |
| `refund_summary` | period | `v_daily_sales` |
| `cancellation_summary` | period | new fixed query (cancelled counts) |
| `customer_segments_overview` | none | Phase 1 engine |
| `top_customers` | by (net_revenue/order_count), limit ≤ 10 | `v_customer_metrics`; Gemini sees aliases only, the response `data` carries UUIDs |
| `new_customers` | period | `v_customer_metrics.first_order_at` |
| `data_freshness` | none | `sync_logs` |

Question length ≤ 500 characters; PII scan; short in-process cache keyed by normalised question, UTC date and freshness marker.

---

## 9. Security, privacy and error-handling summary

- **Authentication reality:** no user identity exists. The temporary operator key (D1) protects Gemini spend and state changes. AI endpoints must not be exposed publicly; in deployment the browser reaches FastAPI only through the Next.js server proxy, which holds the key (never `NEXT_PUBLIC_`). The proxy whitelist must be extended in Phase 6.
- **PII:** the redaction boundary (§6.2) is the only code allowed to build Gemini inputs; a unit test snapshots the exact payload for each prompt and fails if any forbidden field name or value pattern appears.
- **Secrets:** never log keys, headers, prompts, responses or facts; `.env` is never read by tools or tests (`Settings(_env_file=None)` in tests).
- **No autonomous sending:** nothing in the codebase imports an email or SMS library; a Phase 6 check greps for this.
- **Fail closed:** `AI_ENABLED=false` by default; missing Gemini key → 503; missing operator key → 503.
- **Resource limits:** per-call and overall deadlines, concurrency cap, daily budget, question and output size caps.
- **Error hygiene:** fixed messages plus `error_code`, same as the sync router; exception classes only in logs.
- **Existing exposure:** read endpoints already return customer PII to any caller (report §10). The AI work does not widen that: segment lists omit email and phone.

---

## 10. File map

### 10.1 Existing files to modify

| File | Change | Phase |
|---|---|---|
| `backend/app/core/config.py` | Add `gemini_model`, `gemini_fallback_model`, `gemini_timeout_seconds`, `gemini_max_retries`, `gemini_max_output_tokens`, `ai_enabled` (default false), `ai_max_concurrency`, `ai_daily_call_budget`, `ai_reviewer_id`, `ai_primary_currency`. Blank → unset, like existing secrets | 1 (primary currency), 2 (rest) |
| `backend/.env.example` | Names only: the new variables plus the missing `NEXACRM_SYNC_API_KEY`; fix the stale "future" comments | 2, 6 |
| `backend/app/api/v1/__init__.py` | Export `ai_router`, `ai_analyst_router`, `ai_communications_router` | 1, 4, 5 |
| `backend/app/main.py` | Register routers, add "AI" tag descriptions, update `API_DESCRIPTION` | 1, 4, 5 |
| `backend/tests/test_api_contract.py`, `test_config.py` | Adjust for new routes/settings (F7) | 1, 2 |
| `backend/README` | AI section, verification steps | 6 |
| Frontend proxy and `ai-intelligence-view.tsx` | Out of this backend plan; wire in Phase 6 after contracts stabilise | 6 |

No change to `models.py`, `database-schema.sql`, existing repositories or sync services (D9).

### 10.2 New files

```
backend/app/services/ai/
  __init__.py
  constants.py        thresholds, bands, enums, action keys (single source of truth)
  errors.py           AI exception hierarchy
  segmentation.py     pure functions: RFM, lifecycle, flags, at-risk (no DB, no clock)
  metrics.py          loads cohort via repository; per-customer profile; period helpers
  catalog.py          analyst intents, param models, executors
  redaction.py        PII-free payload builders, alias map, PII scanners
  validation.py       schema/enum/number/PII checks, deterministic fallback text
  fingerprint.py      canonical JSON + sha256 + day buckets
  gemini_client.py    wrapper, retry, fallback, budget
  insights.py         Phase 3 orchestration
  business_analyst.py Phase 4 orchestration
  communications.py   Phase 5 orchestration and state machine
  prompts/__init__.py, customer_insight_v1.py, store_overview_v1.py,
         analyst_router_v1.py, analyst_answer_v1.py, draft_v1.py
backend/app/repositories/
  ai_metrics.py       read-only: cohort rows from the views, period/product/cancellation queries, sync freshness
  ai_insights.py      lookup by fingerprint, supersede, insert, list, status update
  communications.py   CRUD and guarded transitions
backend/app/schemas/
  ai_segments.py, ai_insights.py, ai_analyst.py, ai_communications.py
backend/app/api/v1/
  ai.py (status, segments, profile, insights, store overview)
  ai_analyst.py
  ai_communications.py
backend/tests/
  test_ai_segmentation.py, test_ai_metrics_repository.py, test_ai_redaction.py,
  test_ai_validation.py, test_ai_gemini_client.py, test_ai_insights.py,
  test_ai_business_analyst.py, test_ai_communications.py, test_api_ai.py
```

No new dependencies (`google-genai`, `httpx`, `tenacity`, Pydantic, SQLAlchemy are pinned already).

---

## 11. Phased roadmap

Rough effort for a small team (my estimates): P0 1–2 h; P1 1 day; P2 0.5–1 day; P3 1 day; P4 1–1.5 days; P5 1 day; P6 0.5–1 day. Phases 4 and 5 may run in parallel after Phase 3.

### Phase 0 — Verify the report (no code)

Read, do not modify: `database/analytics_views.py` and the view bodies (≈ lines 640–750 of `database-schema.sql`); `repositories/analytics.py`; `database/models.py` (Product columns, view mappings); `core/config.py` (exact attribute names); `schemas/pagination.py`; `schemas/analytics.py` (Decimal serialisation); `api/v1/sync.py` (key comparison); `services/woocommerce/orders.py` (guest creation); one existing test file; the installed `google-genai` signatures.

Answer, in writing: (1) does `v_customer_metrics` include guest profiles and roll up confirmed links? (2) is `last_order_at` order placement? (3) Decimal JSON format; (4) does the deployed DB have an FK from `reviewed_by` to `auth.users`? (5) exact pagination envelope; (6) which Gemini models your key can call.

**Acceptance:** a short findings note; any answer that contradicts Sections 2–4 is raised before Phase 1.

### Phase 1 — Deterministic Customer Intelligence Engine

**Goal:** working segmentation with no Gemini. **Depends on:** Phase 0.
**Modify:** `config.py` (primary currency), `api/v1/__init__.py`, `main.py`, contract test.
**Create:** `constants.py`, `segmentation.py`, `metrics.py`, `repositories/ai_metrics.py`, `schemas/ai_segments.py`, `api/v1/ai.py` (segments and profile only), `tests/test_ai_segmentation.py`, `test_ai_metrics_repository.py`, `test_api_ai.py` (segments).
**Tasks:** pure functions with injected `as_of`; cohort loader (one query over `v_customer_metrics`, pivot by customer in Python); primary-currency resolution; list filtering and pagination in memory (ordering deterministic with UUID tiebreak).
**Acceptance:**
- All Section 4.7 vectors pass, including both M cohorts and boundary B1.
- Counts in `/segments/summary` equal a hand-written SQL check on your real data.
- Multi-currency customer is never summed across currencies.
- Responses contain no email or phone.
- Works with `AI_ENABLED=false` and no Gemini key.
**Risks:** F1–F3; tiny cohorts (M low confidence).

### Phase 2 — Gemini integration

**Goal:** a safe, testable client. **Depends on:** Phase 0 (SDK read); independent of Phase 1 code.
**Modify:** `config.py`, `.env.example`, `test_config.py`.
**Create:** `errors.py`, `gemini_client.py`, `schemas`-level status model, `GET /ai/status` in `ai.py`, `test_ai_gemini_client.py`.
**Tasks:** smoke-verify model IDs (§5.1); implement retry, fallback, semaphore, budget, deadlines; settings validation (blank → unset); status endpoint with cached availability check.
**Acceptance (all with a fake transport/SDK; no network):** timeout, 429, 5xx, invalid JSON, safety block, model-not-found → fallback; retries bounded; no secret or raw SDK text in any exception, log line or response; `/ai/status` never contains the key; `AI_ENABLED=false` → 503.
**Risks:** model IDs change (mitigated by configuration); SDK parameter names; free-tier quota.

### Phase 3 — AI Customer Insights (+ store overview)

**Goal:** verified, cached, stored insights. **Depends on:** Phases 1 and 2.
**Modify:** `api/v1/ai.py`, `main.py` tag text.
**Create:** `redaction.py`, `validation.py`, `fingerprint.py`, `prompts/customer_insight_v1.py`, `prompts/store_overview_v1.py`, `insights.py`, `repositories/ai_insights.py`, `schemas/ai_insights.py`, tests `test_ai_redaction.py`, `test_ai_validation.py`, `test_ai_insights.py`.
**Tasks:** payload builders and payload-snapshot tests; number/PII validators; fingerprint and day buckets; cache lookup; locked supersede-and-insert; priority from risk level; freshness warnings; deterministic fallback templates; operator-key dependency reuse.
**Acceptance:**
- Payload snapshot contains none of the forbidden fields for registered and guest customers.
- Fake Gemini returning an invented number, an unknown `action_key`, or a name → rejected, repaired once, then fallback with `source: "deterministic_fallback"`.
- Same inputs twice → second call is a cache hit with zero Gemini calls.
- After changing the underlying metrics (simulated sync) → new insight, previous becomes `superseded`.
- Two concurrent requests → exactly one active row.
- Fully refunded, cancelled and failed orders never inflate any figure in a snapshot.
- 401 without key; 404 unknown customer; stored `model_name` equals the model actually used.
**Risks:** F4; hallucinated numbers (validator is the control); cost (cache).

### Phase 4 — AI Business Analyst

**Goal:** natural-language questions answered from verified metrics. **Depends on:** Phases 1–3 (client, redaction, validation).
**Modify:** `api/v1/__init__.py`, `main.py`.
**Create:** `catalog.py`, `business_analyst.py`, `prompts/analyst_router_v1.py`, `analyst_answer_v1.py`, `schemas/ai_analyst.py`, `api/v1/ai_analyst.py`, `tests/test_ai_business_analyst.py`; extend `repositories/ai_metrics.py`.
**Acceptance:**
- Fake router returning an unknown intent, a bad period, or SQL-looking params → `unsupported`/422, nothing executed.
- Every catalog intent has a unit test against known data; each new aggregate reconciles with `v_daily_sales` (§4.2).
- Answers whose numbers are not in the facts are rejected and fall back.
- Question containing an email/phone → 400 and **no** Gemini call.
- Code search shows no raw SQL strings built from model output and no `text()` fed by Gemini content.
- Partial-refund product limitation appears in `warnings`.
**Risks:** question-to-intent mismatch (mitigated by `unsupported` path and catalog endpoint); two-call latency.

### Phase 5 — AI Communication Assistant

**Goal:** reviewable drafts, no sending. **Depends on:** Phases 1–3.
**Modify:** `api/v1/__init__.py`, `main.py`, `config.py` (reviewer id already added in Phase 2).
**Create:** `prompts/draft_v1.py`, `communications.py`, `repositories/communications.py`, `schemas/ai_communications.py`, `api/v1/ai_communications.py`, `tests/test_ai_communications.py`.
**Acceptance:**
- Opted-out customer → 409; guest + marketing purpose → 409 (D4); `promotion` without `offer_text` → 422.
- Draft with an invented discount, URL, unreplaced placeholder, or another person's data → rejected/fallback.
- Approve without a configured reviewer → 503; with one → `reviewed_by`/`reviewed_at` set; the database constraint `approved ⇒ reviewed` is never violated.
- Editing an approved draft returns it to `draft` and clears review fields.
- Opt-out set after approval blocks `mark-sent`.
- Duplicate request returns the existing open draft; cool-down enforced.
- Search confirms no email/SMS delivery code or dependency exists.
**Risks:** weak reviewer attribution (F5); legal consent unknown (D4 default is conservative).

### Phase 6 — Integration and final review

**Tasks:** freeze contracts (§8) and publish OpenAPI examples; extend the Next.js proxy whitelist and key handling; wire the AI page; update `.env.example` and README; full test run; security/privacy pass (payload snapshots, log review, grep checks); performance pass (cohort load time on realistic data, in-memory pagination limits); end-to-end demo with synthetic data.
**Acceptance:** Section 13 checklist passes; no unexplained route, setting or log line; documentation lists limitations L1–L4.

---

## 12. Risks and unresolved decisions

| Risk | Level | Mitigation |
|---|---|---|
| Model IDs/quotas change quickly | High | Configurable IDs, fallback, `/ai/status`, smoke call before demo |
| Gemini invents or mis-copies numbers | High | Number validator, one repair, deterministic fallback |
| PII leak to a free-tier API | High | Single redaction boundary, snapshot tests, synthetic demo data |
| Guest/currency semantics differ from assumption | High | Phase 0 verification |
| No real authentication | High | Operator key on mutations, private deployment path, documented limits |
| Recency inflated by refunded orders (L1) | Medium | Documented; later view column |
| `ai_insights` delete conflict (F4) | Low | Do not delete customers; fix constraint in a later migration |
| Render restarts reset budget counters and in-process caches | Low | Acceptable; Google's quota is the real limit |
| Existing contract test breaks (F7) | Low | Update in Phase 1 |
| Tiny datasets produce weak M scores | Low | Documented fallback, low-confidence flag |

**Unresolved (defaults in §3):** D1–D13; legal basis for marketing messages; whether to add a migration for `input_fingerprint`, `source` and a business-analysis type after the MVP; whether recency should exclude fully refunded orders.

---

## 13. Manual verification playbook

1. **Deterministic engine:** run `GET /ai/segments/summary`; pick three customers of different statuses; recompute their counts, `last_order_at` and `days_since_last_order` with read-only SQL against the views; they must match. Move `as_of` in a unit test to confirm day-30/day-31 behaviour.
2. **Refund and cancel integrity:** in the demo store create a cancelled order, a partially refunded order and a fully refunded order for one customer; sync; confirm `net_orders`, `net_revenue` and flags change exactly as Section 4 predicts.
3. **Gemini smoke:** with `AI_ENABLED=true` and a synthetic store, call `/ai/status`, then generate one insight. Check AI Studio usage shows one call, not several.
4. **Cache:** repeat the same request (cache hit, no extra usage); change the customer's data and sync (new insight, old one `superseded`).
5. **PII:** enable payload logging in a test only; confirm no name, email, phone, address or UUID appears; confirm a question with an email returns 400 without a Gemini call.
6. **Failure modes:** unset the key (503), set a wrong model ID (fallback used, visible in `model_name`), disconnect network (504/502 with a fixed message, no stack traces).
7. **Communications:** create, edit, approve, edit again (back to draft), approve, mark-sent; check database rows satisfy the review constraints; opt a customer out and confirm drafts are blocked.
8. **Security:** every mutating `/ai` request without `X-Sync-API-Key` returns 401; nothing sensitive appears in logs or responses.

---

## 14. Implementation sequence for GLM 5.3

### 14.1 Ground rules (give these first, verbatim)

1. Never read, print or modify `backend/.env`; use names only. Tests use `Settings(_env_file=None, …)`.
2. No network and no real Gemini calls in tests; inject a fake client via dependency override and patch repositories at the router import site, as the existing tests do. Use the existing unittest-style conventions.
3. Do not add dependencies. Do not modify `models.py`, `database-schema.sql`, existing repositories or sync services.
4. Python computes every number. Gemini input comes only from `redaction.py`. Never build SQL from model output.
5. Money is `Decimal`; never `float`; never add currencies; reject non-finite values.
6. Error responses use `{"detail", "error_code"}`; never include exception text, SQL, prompts or keys.
7. Read the installed `google-genai` signatures before writing the client; do not guess parameter names.
8. One phase at a time. Finish its acceptance criteria, report the files changed, then stop and wait.
9. **Stop and ask** if Phase 0 contradicts this plan, if a decision in §3 is rejected, or if a file the plan says exists does not.

### 14.2 Ordered checklist

1. **Phase 0:** perform the reads in §11; write the findings note; stop for your approval of D1–D13.
2. **Phase 1:** `constants.py` → `segmentation.py` (+ vector tests) → `repositories/ai_metrics.py` → `metrics.py` → schemas → `api/v1/ai.py` segments/profile → register router and update contract test → run the Phase 1 acceptance list.
3. **Phase 2:** settings and `.env.example` → `errors.py` → `gemini_client.py` (+ fake-transport tests) → `/ai/status` → acceptance list.
4. **Phase 3:** `redaction.py` (+ snapshot tests) → `validation.py` (+ adversarial tests) → `fingerprint.py` → `prompts/*` → `repositories/ai_insights.py` → `insights.py` → endpoints → acceptance list.
5. **Phase 4:** `catalog.py` executors one intent at a time (each with a reconciliation test) → router and answer prompts → `business_analyst.py` → endpoints → acceptance list.
6. **Phase 5:** repository and state machine tests first → `draft_v1.py` → `communications.py` → endpoints → acceptance list.
7. **Phase 6:** contract freeze, proxy/frontend wiring (separate task), docs, full test run, the §13 playbook, final report listing limitations L1–L4 and any deviations from this plan.
