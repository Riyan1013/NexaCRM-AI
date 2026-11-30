/**
 * Server-only access to the backend (used by route handlers under src/app/api).
 * NEVER import this from a client component.
 * Secrets come from frontend/.env.local (no NEXT_PUBLIC_ prefix):
 *   NEXACRM_SYNC_API_KEY   shared secret expected by FastAPI as X-Sync-API-Key
 *   BACKEND_URL            optional, defaults to NEXT_PUBLIC_API_URL / http://localhost:8000
 */
export const BACKEND_ORIGIN = (
  process.env.BACKEND_URL ??
  process.env.NEXT_PUBLIC_API_URL ??
  "http://localhost:8000"
).replace(/\/+$/, "");

export function getSyncApiKey(): string | null {
  const key = process.env.NEXACRM_SYNC_API_KEY?.trim();
  return key ? key : null;
}
