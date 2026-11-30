# NexaCRM AI

AI-powered CRM platform. FastAPI + Supabase backend (`backend/`), Next.js 16 frontend (`frontend/`). Controlled demo mode: no auth. WooCommerce data is synchronized into Postgres.

## Run
- Backend: from `backend/`, `.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000`. On Windows psycopg async needs a Selector event loop; plain uvicorn on Windows may fail with "ProactorEventLoop" (run uvicorn through a small asyncio.run(..., loop_factory=SelectorEventLoop) launcher).
- Frontend: from `frontend/`, `npm run dev`. Copy `frontend/.env.example` to `frontend/.env.local`.
- Next proxies `/api/v1/*` and `/health/*` to `BACKEND_URL` (default http://localhost:8000), so the browser is same-origin (no CORS needed).

## Frontend map (`frontend/src`)
- `app/(app)/<route>/page.tsx`: 11 screens (dashboard, customers, customers/[id], orders, orders/[id], products, analytics, ai-intelligence, woocommerce, sync-history, settings). `/` redirects to `/dashboard`.
- `app/api/sync/[entity]/route.ts` + `status/route.ts`: server-only proxy for sync. Holds `NEXACRM_SYNC_API_KEY` (server env, never `NEXT_PUBLIC_`) and sends `X-Sync-API-Key` to FastAPI. Whitelists products|customers|orders, same-origin check.
- `features/<screen>/*-view.tsx`: screen implementations (client components).
- `features/dashboard/`: `dashboard-view.tsx` (Stitch-fidelity executive dashboard) + `kpi-card.tsx` (KPI card with real delta chip, sparkline or donut gauge). `components/charts/sparkline.tsx` is the shared inline sparkline; `revenue-chart.tsx` takes an optional `compare` series (prior window, dashed).
- `components/ui` (primitives, data-table, status badges, avatar), `components/layout` (sidebar, topbar, app-shell, nav), `components/charts`. Sidebar (Stitch sidebar reference): `bg-sidebar` (#223247) surface, brand + tagline "Beyond Customer Management" + real backend version chip, WooCommerce store-connection panel (derived from `/health/ready` + sync-proxy `configured` + newest sync log; always marked "Demo store"), Workspace / Platform & Sync groups, demo-mode footer. Topbar: route breadcrumbs, disabled single-store pill, demo-mode indicator, ⌘K customer search, readiness pill, notifications bell (honest empty state).
- `lib/api` (types mirror backend schemas, axios client, endpoints), `lib/hooks/queries.ts` (TanStack Query hooks), `lib/format.ts`, `lib/sales.ts`.
- Design tokens in `app/globals.css` (Executive Precision: indigo #4F46E5, navy #0F172A, Inter + Plus Jakarta Sans, 260px sidebar).

## Decisions
- Only real endpoints/fields are used. AI Intelligence is a labelled "coming soon" UI (no fabricated output). Settings follows the Stitch "Settings Hub" layout (tabs + 8/4 two-column grid) but stays read-only: no settings API exists, so it shows only live data (readiness, sync logs, record counts, order currency, sync-key status) and labels everything else unavailable — no fake inputs or toggles.
- `Card` has no padding by default; content-only cards need `p-5`.
- Page size max 100 on the backend; dashboard KPIs use `total_records` and date windows.
- Dashboard follows the Stitch `code.html` layout (header + 4 KPIs + 2/1 chart row + recent orders). Fabricated Stitch blocks were replaced by real ones: RFM segments → top products by net line sales (RFM labelled coming soon), "net realized profit" → gross/refunds/net/AOV (no cost data). Prior-period deltas come from a double-length window; when the baseline is 0 the card says "No prior-period baseline" instead of a fake %.
- Dashboard "Sync Now" runs products → customers → orders through the existing server-side sync proxy; disabled with an explanation when `NEXACRM_SYNC_API_KEY` is not configured.

## Open to-dos
- Backend gaps: AI/Gemini service, RFM/segments, customer list spend/last-order, webhooks/credentials management, auth.
- Set `NEXACRM_SYNC_API_KEY` in `frontend/.env.local` (same value as backend) to enable the Sync buttons.
