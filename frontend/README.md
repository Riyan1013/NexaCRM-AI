# NexaCRM AI --- Frontend

The NexaCRM AI frontend is a Next.js 16 application built with React,
TypeScript, Tailwind CSS, TanStack Query, and Axios.

## Run locally

Prerequisites: Node.js and npm.

``` powershell
cd R:\WORK\NexaCRM-AI\frontend
npm ci
Copy-Item .env.example .env.local
```

Configure `.env.local`:

``` dotenv
BACKEND_URL=http://localhost:8000
NEXACRM_SYNC_API_KEY=
```

Set `NEXACRM_SYNC_API_KEY` to the same value configured by the backend
when enabling protected synchronization. It is server-only; do not
rename it with a `NEXT_PUBLIC_` prefix.

Start the development server:

``` powershell
npm run dev
```

Open `http://localhost:3000`.

## Scripts

``` powershell
npm run dev
npm run build
npm run start
npm run lint
```

## Application structure

-   `src/app/` --- App Router pages and server-side API proxy routes.
-   `src/features/` --- dashboard, customer, order, product, analytics,
    WooCommerce, sync-history, settings, and AI-intelligence views.
-   `src/components/` --- shared UI, layout, and chart components.
-   `src/lib/api/` --- API client, types, and endpoint definitions.
-   `src/lib/hooks/` --- TanStack Query hooks.

## Backend proxy

The Next.js application proxies `/api/v1/*` and `/health/*` to the
FastAPI backend using `BACKEND_URL` (default `http://localhost:8000`).
This keeps browser requests same-origin.

Sync actions use server-side API routes under `src/app/api/sync/`. Those
routes forward the server-only `NEXACRM_SYNC_API_KEY` to the backend. Do
not expose this key to client-side code.

## AI proxy

All Phase 3 AI calls go through `src/app/api/ai/[...path]/route.ts`
instead of the `/api/v1` rewrite, because the AI router requires the
`X-Sync-API-Key` header and a rewrite cannot attach a secret:

- The browser calls `GET`, `POST` or `PATCH` under `/api/ai/...`.
- The route handler resolves the request against an explicit path and
  method allowlist (`src/lib/server/ai-proxy.ts`), rejects traversal or
  encoded segments, and requires a same-origin request for `POST`/`PATCH`.
- It attaches `X-Sync-API-Key` from the server-only environment and
  forwards the query string and JSON body to
  `${BACKEND_URL}/api/v1/ai/...`.
- It preserves the upstream status, body and content type, always sends
  `Cache-Control: no-store`, and never returns the key.

The client helpers live in `src/lib/api/ai-endpoints.ts` (`api.ai`) and
the TanStack Query hooks in `src/lib/hooks/ai-queries.ts`. `GET
/ai/status` returns 503 when AI is disabled or unconfigured; the status
hook treats that as an "unavailable" state rather than an error.

### Timeouts

- AI proxy upstream deadline: 60 seconds (`AI_PROXY_TIMEOUT_MS`).
- Frontend AI request timeout: 65 seconds (`AI_REQUEST_TIMEOUT_MS`).
- Unrelated Phase 1/2 requests keep their existing shorter timeouts.

Timeouts map to `504 ai_proxy_timeout`; an unreachable backend maps to
`502 ai_proxy_unreachable`; a missing server key maps to
`503 ai_proxy_not_configured`.

## Tests

Frontend tests use Vitest and run against the proxy helpers and route
handler with mocked `fetch` (no backend or network required):

``` powershell
cd R:\WORK\NexaCRM-AI\frontend
npm test
```

Use `npm run test:watch` while iterating.

## Feature status

The frontend displays live CRM and analytics data supplied by the
backend. The AI Intelligence area is labelled as coming soon;
Gemini-generated insights and communication drafts are not yet
implemented. The application is currently intended for controlled demo
use and does not provide authentication.
