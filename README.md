# NexaCRM AI

**Beyond Customer Management. Towards Customer Intelligence.**

NexaCRM AI is a demo-mode customer relationship management platform that
brings WooCommerce customer, product, and order data into one place. It
provides CRM views, sales analytics, synchronization history, and a
dashboard backed by a FastAPI API and Supabase/PostgreSQL.

> **Project status:** Core CRM views, read-only data APIs, analytics,
> and WooCommerce synchronization are implemented. Gemini-powered
> intelligence and advanced customer segmentation are planned and are
> not represented as completed features.

## Highlights

-   Dashboard with sales and customer metrics, charts, and recent
    orders.
-   Customer, order, and product browsing.
-   Analytics based on synchronized database records.
-   On-demand WooCommerce synchronization for products, customers, and
    orders.
-   Synchronization history and status visibility.
-   Server-side Next.js proxy for backend API and protected sync
    requests.
-   AI Intelligence area presented as a coming-soon capability.

## Architecture

  -----------------------------------------------------------------------
  Layer                   Technology              Responsibility
  ----------------------- ----------------------- -----------------------
  Frontend                Next.js 16, React,      CRM interface and
                          TypeScript, Tailwind    same-origin API proxy
                          CSS

  Backend                 Python 3.13, FastAPI    API routes, WooCommerce
                                                  integration, data
                                                  access

  Database                Supabase PostgreSQL     Persisted CRM and
                                                  synchronized commerce
                                                  data

  ORM / database access   SQLAlchemy async,       Backend database
                          Psycopg 3               connectivity

  Data source             WooCommerce REST API v3 Product, customer, and
                                                  order synchronization

  Frontend data fetching  TanStack Query, Axios   API requests and
                                                  server-state caching

  Testing                 Pytest                  Backend tests
  -----------------------------------------------------------------------

The browser communicates with the Next.js application. Next.js proxies
`/api/v1/*` and `/health/*` to FastAPI using `BACKEND_URL`. Sync
requests use a server-only `NEXACRM_SYNC_API_KEY`; do not expose it
through a `NEXT_PUBLIC_` variable.

## Repository layout

``` text
NexaCRM-AI/
├── backend/
│   ├── app/
│   │   ├── api/v1/             # CRM, analytics, sync, and sync-log routes
│   │   ├── core/               # Configuration
│   │   ├── database/           # Database models and session management
│   │   ├── integrations/       # External integrations
│   │   ├── repositories/       # Data access
│   │   ├── schemas/            # API schemas
│   │   └── services/           # WooCommerce sync and supporting services
│   ├── tests/
│   ├── database-schema.sql
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── app/                # Routes and Next.js API proxy
│   │   ├── components/
│   │   ├── features/           # Dashboard and CRM screens
│   │   └── lib/                # API client, hooks, and utilities
│   ├── package.json
│   └── .env.example
├── docs/
│   ├── video/                  # Planning and result demonstration videos
│   └── ...                     # Architecture and implementation documents
├── AGENT.md
├── README.md
└── .gitignore
```

## Features and implementation status

### Implemented

-   Dashboard and CRM interface for customers, orders, and products.
-   Read-only customer, order, and product API routes.
-   Analytics API and dashboard metrics.
-   WooCommerce product, customer, and order synchronization.
-   Sync API protected by a server-side API key.
-   Sync-log history.
-   Database schema and asynchronous database access.
-   Frontend server-side API proxy and query hooks.

### Planned / not yet implemented

-   Google Gemini integration and AI-generated customer insights.
-   RFM customer segmentation.
-   Natural-language business analyst.
-   Personalized communication drafting.
-   Authentication and authorization.
-   Production deployment and operational hardening.

The AI Intelligence screen is a labelled coming-soon area. Do not
interpret it as evidence that Gemini-powered features are already
active.

## Prerequisites

-   Python 3.13
-   Node.js and npm
-   A Supabase PostgreSQL database
-   A WooCommerce store with REST API access for synchronization

## Local setup

### 1. Backend

Open PowerShell:

``` powershell
cd R:\WORK\NexaCRM-AI\backend

# Create and activate a virtual environment if one does not already exist.
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install backend dependencies.
python -m pip install -r requirements.txt

# Create your local environment file.
Copy-Item .env.example .env
```

Edit `backend/.env` with your own database and WooCommerce
configuration. Configure the sync API key as required by the backend
settings. Never commit this file.

Start the API using the project's configured Uvicorn entry point:

``` powershell
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

On Windows, if the async Psycopg driver reports an event-loop
compatibility error, use the Selector event-loop launcher/workaround
documented in `AGENT.md` rather than changing database code blindly.

FastAPI interactive documentation is available at
`http://localhost:8000/docs` when the server is running.

### 2. Frontend

In a second PowerShell window:

``` powershell
cd R:\WORK\NexaCRM-AI\frontend

npm ci
Copy-Item .env.example .env.local
```

Edit `frontend/.env.local`:

-   Set `BACKEND_URL=http://localhost:8000`.
-   Set `NEXACRM_SYNC_API_KEY` to the same local value configured for
    the backend sync endpoint.
-   Keep the sync key server-only. Do not prefix it with `NEXT_PUBLIC_`.

Start Next.js:

``` powershell
npm run dev
```

Open `http://localhost:3000`.

### 3. Database

Use the SQL reference at `backend/database-schema.sql` to provision the
database schema in your Supabase PostgreSQL project. Configure the
backend database connection using the local environment file. Do not put
database credentials or service-role keys in frontend-exposed variables.

## Useful commands

### Frontend

``` powershell
npm run dev
npm run build
npm run lint
```

### Backend

``` powershell
python -m pytest -q
```

Run backend commands from the `backend/` directory with its virtual
environment activated.

## API overview

The API v1 router modules include:

  Resource    Module           Purpose
  ----------- ---------------- -------------------------------------
  Customers   `customers.py`   Read customer records
  Orders      `orders.py`      Read orders and related order data
  Products    `products.py`    Read product records
  Analytics   `analytics.py`   Sales and customer metrics
  Sync        `sync.py`        Trigger WooCommerce synchronization
  Sync logs   `sync_logs.py`   Read synchronization history

Operational endpoints:

  Method   Path              Purpose
  -------- ----------------- -----------------------------------
  GET      `/`               Application metadata
  GET      `/health`         Basic health check
  GET      `/health/ready`   Database readiness check
  GET      `/docs`           Interactive OpenAPI documentation

The API v1 prefix is configurable and defaults to `/api/v1`. Sync
endpoints require the configured `X-Sync-API-Key` header.

## Demo videos and project materials

-   Planning presentation video:
    [`NexaCRM AI planinng .mp4`](docs/video/NexaCRM%20AI%20planinng%20.mp4)
-   Result demonstration video:
    [`NexaCRM AI — Result Video .mp4`](docs/video/NexaCRM%20AI%20%E2%80%94%20Result%20Video%20.mp4)
-   Planning presentation:
    [`NexaCRM_AI_Planning_Presentation.pptx`](docs/NexaCRM_AI_Planning_Presentation.pptx)
-   Backend implementation plan:
    [`NexaCRM-AI-Backend-Implementation-Plan.md`](docs/NexaCRM-AI-Backend-Implementation-Plan.md)

## Security notes

-   Never commit `.env`, `.env.local`, API keys, database passwords, or
    WooCommerce credentials.
-   Keep WooCommerce and sync credentials on the backend/server side.
-   Never expose secrets using `NEXT_PUBLIC_` variables.
-   Use least-privilege WooCommerce REST API credentials for the demo.
-   Treat customer data as private. Avoid sending personally
    identifiable information to external AI services.
-   AI-generated customer communications should require human review
    before sending.
-   This project currently uses controlled demo mode; authentication and
    authorization are future work.

## Project context

NexaCRM AI was developed for the Freshers Hack-AI-thon 2026. The project
aims to help small and medium-sized businesses turn everyday customer
and sales data into clearer operational insights.
