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

## Feature status

The frontend displays live CRM and analytics data supplied by the
backend. The AI Intelligence area is labelled as coming soon;
Gemini-generated insights and communication drafts are not yet
implemented. The application is currently intended for controlled demo
use and does not provide authentication.
