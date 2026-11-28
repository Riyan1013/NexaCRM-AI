# NexaCRM AI

AI-powered Customer Relationship Management and Intelligence Platform.

NexaCRM AI is a standalone CRM that will synchronize customer, product, and order data from WooCommerce, calculate deterministic customer analytics, and use Google Gemini to interpret those analytics and draft customer communications for human review.

## Agreed architecture

| Layer | Technology |
|---|---|
| Frontend | Next.js, TypeScript, Tailwind CSS |
| Backend | Python 3.13, FastAPI |
| Database | Supabase PostgreSQL |
| E-commerce integration | WooCommerce REST API v3 |
| AI service | Google Gemini API |
| Backend testing | Pytest |

The frontend communicates only with the FastAPI backend. The backend owns database access, WooCommerce credentials, analytics calculations, and Gemini requests. The browser must never receive WooCommerce or Gemini secrets.

## Current implementation status

**Implemented**

- Repository hygiene: root `.gitignore`.
- Backend configuration through Pydantic Settings v2.
- FastAPI application factory with application metadata.
- CORS middleware driven by configuration.
- Asynchronous SQLAlchemy engine and session factory using Psycopg 3.
- FastAPI lifespan initialization and disposal of database resources.
- `GET /`, `GET /health`, and `GET /health/ready` endpoints.
- Isolated tests for configuration, metadata, health, CORS, database configuration, lifespan cleanup, and mocked readiness behavior.
- Supabase schema deployed and verified separately; `backend/database-schema.sql` remains the executable reference.
- Planning, architecture, and database-design documentation in `docs/`.

**Not implemented yet**

- SQLAlchemy ORM models and repository layer.
- Customer, order, product, analytics, sync, insight, or communication endpoints.
- WooCommerce synchronization.
- Google Gemini integration.
- Authentication and authorization.
- Next.js frontend.
- Deployment configuration.

The backend initializes an asynchronous database engine at startup and exposes a readiness check. It does not create tables, run migrations, or initialize the Supabase schema. The basic `/health` endpoint remains independent of database connectivity.

## Project structure

```text
NexaCRM-AI/
├── backend/
│   ├── app/
│   │   ├── api/                    # Reserved for versioned routers
│   │   ├── core/
│   │   │   └── config.py
│   │   ├── database/
│   │   │   └── session.py          # Async engine, session factory, get_db
│   │   ├── schemas/
│   │   │   └── health.py
│   │   ├── services/               # Reserved for business services
│   │   ├── __init__.py
│   │   └── main.py
│   ├── tests/
│   │   ├── test_app.py
│   │   ├── test_config.py
│   │   ├── test_database.py
│   │   └── test_readiness.py
│   ├── .env.example
│   ├── database-schema.sql
│   └── requirements.txt
├── docs/
│   ├── 01-implementation-plan.md
│   ├── 02-system-architecture.md
│   ├── 03-database-design.md
│   └── diagrams/
├── frontend/                 # Reserved for the Next.js application
└── .gitignore
```

## Backend setup

Prerequisites:

- Python 3.13.2
- The existing virtual environment at `backend/.venv`

From PowerShell:

```powershell
Set-Location R:\WORK\NexaCRM-AI\backend
.\.venv\Scripts\Activate.ps1
```

Create a local environment file only when needed:

```powershell
Copy-Item .env.example .env
```

Then edit `.env` with local values. Do not commit `.env` or real credentials. The application runs with development defaults even when `.env` is absent.

## Run the backend

```powershell
Set-Location R:\WORK\NexaCRM-AI\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Endpoints:

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Application metadata and links |
| GET | `/health` | Health check; no database dependency |
| GET | `/health/ready` | Database readiness check; returns 200 or 503 |
| GET | `/docs` | Interactive OpenAPI documentation |
| GET | `/openapi.json` | OpenAPI schema |

## Run tests

The tests are compatible with both the standard-library `unittest` runner and Pytest. Readiness tests use mocked sessions and do not require Supabase connectivity.

Run with Pytest:

```powershell
Set-Location R:\WORK\NexaCRM-AI\backend
.\.venv\Scripts\python.exe -m pytest -q
```

Run with `unittest`:

```powershell
Set-Location R:\WORK\NexaCRM-AI\backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Configuration

Settings are loaded from environment variables and, when present, `backend/.env`.

| Variable | Purpose | Development default |
|---|---|---|
| `APP_NAME` | Application display name | `NexaCRM AI` |
| `APP_ENV` | `development`, `testing`, `staging`, or `production` | `development` |
| `DEBUG` | FastAPI debug mode | `true` |
| `API_V1_PREFIX` | Prefix reserved for versioned API routes | `/api/v1` |
| `CORS_ORIGINS` | Comma-separated origins or a JSON array | `http://localhost:3000` |
| `DATABASE_URL` | PostgreSQL connection URL | Local placeholder |
| `DB_POOL_SIZE` | Base SQLAlchemy pool size | `5` |
| `DB_MAX_OVERFLOW` | Additional pooled connections | `5` |
| `DB_POOL_TIMEOUT` | Pool checkout timeout in seconds | `30` |
| `DB_POOL_RECYCLE` | Recycle pooled connections after seconds | `1800` |
| `DB_CONNECT_TIMEOUT` | Database connection timeout in seconds | `10` |
| `GEMINI_API_KEY` | Future Gemini API key | Empty |
| `WOOCOMMERCE_STORE_URL` | Future WooCommerce store URL | Empty |
| `WOOCOMMERCE_CONSUMER_KEY` | Future WooCommerce consumer key | Empty |
| `WOOCOMMERCE_CONSUMER_SECRET` | Future WooCommerce consumer secret | Empty |

Secrets are represented with Pydantic `SecretStr` and are not included in normal string representations. Bare `postgresql://` and `postgres://` database URLs are upgraded to the `postgresql+psycopg://` async driver at engine creation.

## Documentation

- [Implementation plan](docs/01-implementation-plan.md)
- [System architecture](docs/02-system-architecture.md)
- [Database design](docs/03-database-design.md)
- [Executable schema](backend/database-schema.sql)

## Security notes

- Never commit `.env` files or real credentials.
- Keep WooCommerce and Gemini credentials on the backend.
- Do not expose the Supabase database password or service-role key to the frontend.
- Do not send raw customer personally identifiable information to Gemini.
- AI-generated communications require human review before sending.

## Next increments

1. SQLAlchemy ORM models and repository layer.
2. Read-only customer, order, product, and analytics endpoints.
3. Authentication and reviewer identity.
4. Guest-link review workflow.
5. WooCommerce synchronization.
6. AI insights and communication drafting.
7. Next.js frontend.
8. Deployment and final testing.
