/**
 * Centralised runtime configuration.
 *
 * Only non-secret values may live in NEXT_PUBLIC_ variables. The synchronization
 * API key is read exclusively on the server (see src/app/api/sync/*).
 */
// Empty origin = same-origin: Next.js rewrites /api/v1/* and /health/* to FastAPI (see next.config.ts).
// Set NEXT_PUBLIC_API_URL only to call the backend directly (then its CORS_ORIGINS must allow this site).
export const API_ORIGIN = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");
export const API_PREFIX = "/api/v1";
export const API_BASE_URL = `${API_ORIGIN}${API_PREFIX}`;

export const DEFAULT_PAGE_SIZE = 20;
export const PAGE_SIZE_OPTIONS = [10, 20, 50, 100] as const;

/** Header the browser sends to our own Next.js sync proxy (never to FastAPI). */
export const SYNC_PROXY_PATH = "/api/sync";
