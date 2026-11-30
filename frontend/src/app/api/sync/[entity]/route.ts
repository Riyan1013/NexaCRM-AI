import { NextResponse, type NextRequest } from "next/server";
import { BACKEND_ORIGIN, getSyncApiKey } from "@/lib/server/backend";

const ENTITIES = new Set(["products", "customers", "orders"]);
const SYNC_TIMEOUT_MS = 14 * 60_000;

function fail(status: number, detail: string, code?: string) {
  return NextResponse.json({ detail, error_code: code ?? null }, { status, headers: { "Cache-Control": "no-store" } });
}

/** Browsers send Origin on cross-site POSTs; refuse anything not from this host. */
function isSameOrigin(req: NextRequest): boolean {
  const origin = req.headers.get("origin");
  if (!origin) return true; // non-browser/same-origin fetch without Origin
  try {
    return new URL(origin).host === req.headers.get("host");
  } catch {
    return false;
  }
}

/**
 * Secure sync trigger. The browser calls POST /api/sync/{entity}; this server-side
 * handler adds X-Sync-API-Key (never exposed to the client) and forwards to FastAPI.
 */
export async function POST(req: NextRequest, ctx: RouteContext<"/api/sync/[entity]">) {
  const { entity } = await ctx.params;
  if (!ENTITIES.has(entity)) return fail(404, "Unknown synchronization target.", "unknown_entity");
  if (!isSameOrigin(req)) return fail(403, "Cross-origin requests are not allowed.", "forbidden_origin");

  const key = getSyncApiKey();
  if (!key) {
    return fail(
      503,
      "Synchronization is not configured on the frontend server. Set NEXACRM_SYNC_API_KEY in frontend/.env.local and restart.",
      "sync_not_configured",
    );
  }

  try {
    const upstream = await fetch(`${BACKEND_ORIGIN}/api/v1/sync/${entity}`, {
      method: "POST",
      headers: { "X-Sync-API-Key": key, Accept: "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(SYNC_TIMEOUT_MS),
    });
    const text = await upstream.text();
    return new NextResponse(text, {
      status: upstream.status,
      headers: {
        "Content-Type": upstream.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store",
      },
    });
  } catch (err) {
    const timedOut = err instanceof Error && (err.name === "TimeoutError" || err.name === "AbortError");
    return fail(
      timedOut ? 504 : 502,
      timedOut ? "The synchronization is taking longer than expected. Check Synchronization History." : "Cannot reach the NexaCRM backend.",
      timedOut ? "sync_timeout" : "backend_unreachable",
    );
  }
}
