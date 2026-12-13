/**
 * Server-side AI proxy.
 *
 * The browser calls `GET/POST/PATCH /api/ai/...`; this handler validates the
 * path and method against the allowlist in `@/lib/server/ai-proxy`, attaches
 * the server-only `X-Sync-API-Key`, and forwards to FastAPI's
 * `/api/v1/ai/...`. The key never reaches the browser.
 *
 * This handler is deliberately separate from the `/api/v1` rewrite: the
 * rewrite cannot attach a secret header, and a dynamic handler below
 * `/api/v1` could be shadowed by that rewrite.
 */

import { NextResponse, type NextRequest } from "next/server";
import { BACKEND_ORIGIN, getSyncApiKey } from "@/lib/server/backend";
import {
  AI_PROXY_TIMEOUT_MS,
  buildUpstreamHeaders,
  buildUpstreamUrl,
  failProxy,
  forwardUpstreamResponse,
  isAbortError,
  isSameOrigin,
  isTimeoutError,
  resolveAiRoute,
  type AiProxyMethod,
} from "@/lib/server/ai-proxy";

/** Explicit context type: avoids depending on generated route types in tests. */
interface AiRouteContext {
  params: Promise<{ path: string[] }>;
}

async function handleAiProxy(
  req: NextRequest,
  ctx: AiRouteContext,
  method: AiProxyMethod,
): Promise<NextResponse> {
  const { path: pathSegments } = await ctx.params;
  const route = resolveAiRoute(pathSegments);
  if (!route) {
    return failProxy(404, "Unknown AI endpoint.", "ai_proxy_not_found");
  }

  if (!route.methods.includes(method)) {
    return failProxy(
      405,
      "Method not allowed for this AI endpoint.",
      "ai_proxy_method_not_allowed",
      { Allow: route.methods.join(", ") },
    );
  }

  if (method !== "GET" && !isSameOrigin(req)) {
    return failProxy(
      403,
      "Cross-origin requests are not allowed.",
      "ai_proxy_forbidden_origin",
    );
  }

  const apiKey = getSyncApiKey();
  if (!apiKey) {
    return failProxy(
      503,
      "The AI proxy is not configured on the frontend server. Set NEXACRM_SYNC_API_KEY in frontend/.env.local and restart.",
      "ai_proxy_not_configured",
    );
  }

  const hasBody = method !== "GET";
  const contentType = hasBody
    ? req.headers.get("content-type") ?? "application/json"
    : null;
  const body = hasBody ? await req.text() : undefined;

  // Abort when either the browser cancels (req.signal) or the upstream
  // deadline expires. `AbortSignal.any` is available in the Node runtime.
  const timeoutSignal = AbortSignal.timeout(AI_PROXY_TIMEOUT_MS);
  const signal = AbortSignal.any([req.signal, timeoutSignal]);

  try {
    const upstream = await fetch(
      buildUpstreamUrl(BACKEND_ORIGIN, route.path, req.nextUrl.search),
      {
        method,
        headers: buildUpstreamHeaders(apiKey, contentType),
        body,
        cache: "no-store",
        signal,
      },
    );
    return await forwardUpstreamResponse(upstream);
  } catch (err) {
    if (timeoutSignal.aborted || isTimeoutError(err)) {
      return failProxy(
        504,
        "The AI request timed out.",
        "ai_proxy_timeout",
      );
    }
    if (req.signal.aborted || isAbortError(err)) {
      return failProxy(
        499,
        "The AI request was cancelled.",
        "ai_proxy_aborted",
      );
    }
    return failProxy(
      502,
      "Cannot reach the NexaCRM AI backend.",
      "ai_proxy_unreachable",
    );
  }
}

export async function GET(
  req: NextRequest,
  ctx: AiRouteContext,
): Promise<NextResponse> {
  return handleAiProxy(req, ctx, "GET");
}

export async function POST(
  req: NextRequest,
  ctx: AiRouteContext,
): Promise<NextResponse> {
  return handleAiProxy(req, ctx, "POST");
}

export async function PATCH(
  req: NextRequest,
  ctx: AiRouteContext,
): Promise<NextResponse> {
  return handleAiProxy(req, ctx, "PATCH");
}
