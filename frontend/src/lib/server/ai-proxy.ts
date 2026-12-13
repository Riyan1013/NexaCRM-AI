/**
 * Server-only helpers for the AI proxy route handler.
 *
 * The browser talks to `/api/ai/...` on this Next.js server. The route
 * handler validates the request against the explicit allowlists below,
 * attaches the server-only `X-Sync-API-Key`, and forwards to FastAPI's
 * `/api/v1/ai/...`. Nothing here is imported by client components.
 *
 * Security rules enforced here:
 *   - only the registered AI paths and their documented methods are allowed;
 *   - path segments that could traverse (`..`, `.`, slashes, percent
 *     escapes, control characters) are rejected before any request is made;
 *   - POST/PATCH require a same-origin browser request (CSRF mitigation);
 *   - the key is only ever written into an outgoing request header and is
 *     never copied into a response, log, or error body.
 */

import { NextResponse, type NextRequest } from "next/server";

/** Upstream deadline. The backend insight/draft deadline is 45 seconds. */
export const AI_PROXY_TIMEOUT_MS = 60_000;

export type AiProxyMethod = "GET" | "POST" | "PATCH";

export interface AiProxyRoute {
  /** Normalised path below `/api/v1/ai`, for example `customers/<uuid>/insight`. */
  path: string;
  methods: readonly AiProxyMethod[];
}

const UUID_PATTERN =
  "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";

/**
 * Explicit path allowlist. Regexes are anchored so a prefix match can never
 * widen the contract. `communications/drafts` is intentionally listed
 * before the generic `communications/<uuid>` rule; regex matching is
 * unambiguous because `drafts` is not a UUID.
 */
const AI_ROUTES: ReadonlyArray<{
  pattern: RegExp;
  methods: readonly AiProxyMethod[];
}> = [
  { pattern: /^status$/, methods: ["GET"] },
  { pattern: /^segments\/customers$/, methods: ["GET"] },
  { pattern: /^segments\/summary$/, methods: ["GET"] },
  {
    pattern: new RegExp(`^customers/${UUID_PATTERN}/profile$`),
    methods: ["GET"],
  },
  {
    pattern: new RegExp(`^customers/${UUID_PATTERN}/insight$`),
    methods: ["POST"],
  },
  {
    pattern: new RegExp(`^customers/${UUID_PATTERN}/communication-options$`),
    methods: ["GET"],
  },
  { pattern: /^communications$/, methods: ["GET"] },
  { pattern: /^communications\/drafts$/, methods: ["POST"] },
  {
    pattern: new RegExp(`^communications/${UUID_PATTERN}$`),
    methods: ["GET", "PATCH"],
  },
  {
    pattern: new RegExp(`^communications/${UUID_PATTERN}/transition$`),
    methods: ["POST"],
  },
];

const CONTROL_CHARACTERS = /[\u0000-\u001f\u007f]/;

/**
 * Reject any segment that is empty, a traversal marker, contains a path
 * separator or an encoded escape, or contains control characters.
 */
export function isUnsafePathSegment(segment: string): boolean {
  if (segment.length === 0) return true;
  if (segment === "." || segment === "..") return true;
  if (segment.includes("/") || segment.includes("\\")) return true;
  if (segment.includes("%")) return true;
  if (CONTROL_CHARACTERS.test(segment)) return true;
  return false;
}

/**
 * Resolve a catch-all path to an allowlisted route, or `null` when the path
 * is unknown or unsafe. Never returns a path that was not matched by the
 * allowlist.
 */
export function resolveAiRoute(
  pathSegments: readonly string[],
): AiProxyRoute | null {
  if (pathSegments.length === 0 || pathSegments.length > 4) return null;
  for (const segment of pathSegments) {
    if (isUnsafePathSegment(segment)) return null;
  }
  const path = pathSegments.join("/");
  if (path.length > 200) return null;

  const match = AI_ROUTES.find((route) => route.pattern.test(path));
  if (!match) return null;
  return { path, methods: match.methods };
}

/** Build the upstream FastAPI URL, preserving the original query string. */
export function buildUpstreamUrl(
  backendOrigin: string,
  path: string,
  search = "",
): string {
  const origin = backendOrigin.replace(/\/+$/, "");
  const query = search && search !== "?"
    ? search.startsWith("?")
      ? search
      : `?${search}`
    : "";
  return `${origin}/api/v1/ai/${path}${query}`;
}

/** Only outgoing headers are constructed here; nothing from the browser is copied. */
export function buildUpstreamHeaders(
  apiKey: string,
  contentType?: string | null,
): Headers {
  const headers = new Headers();
  headers.set("Accept", "application/json");
  headers.set("X-Sync-API-Key", apiKey);
  if (contentType) headers.set("Content-Type", contentType);
  return headers;
}

/**
 * Browsers send Origin on cross-site POSTs; refuse anything not from this
 * host. Requests without an Origin (non-browser or same-origin fetch) are
 * accepted.
 */
export function isSameOrigin(req: NextRequest): boolean {
  const origin = req.headers.get("origin");
  if (!origin) return true;
  try {
    return new URL(origin).host === req.headers.get("host");
  } catch {
    return false;
  }
}

/** Standard proxy error body; mirrors the backend's `{detail,error_code}`. */
export function failProxy(
  status: number,
  detail: string,
  errorCode: string,
  extraHeaders?: Record<string, string>,
): NextResponse {
  return NextResponse.json(
    { detail, error_code: errorCode },
    {
      status,
      headers: { "Cache-Control": "no-store", ...extraHeaders },
    },
  );
}

/**
 * Copy only the safe upstream response fields: status, body, content type
 * and (when present) Retry-After. The key is never part of the response.
 */
export async function forwardUpstreamResponse(
  upstream: Response,
): Promise<NextResponse> {
  const body = await upstream.text();
  const headers = new Headers();
  headers.set(
    "Content-Type",
    upstream.headers.get("content-type") ?? "application/json",
  );
  headers.set("Cache-Control", "no-store");
  const retryAfter = upstream.headers.get("retry-after");
  if (retryAfter) headers.set("Retry-After", retryAfter);

  return new NextResponse(body, { status: upstream.status, headers });
}

/** Read an error's `name` without requiring an `Error` instance (DOMException). */
function errorName(err: unknown): string | null {
  if (typeof err !== "object" || err === null || !("name" in err)) return null;
  const name = (err as { name: unknown }).name;
  return typeof name === "string" ? name : null;
}

/** True for the `AbortSignal.timeout()` rejection. */
export function isTimeoutError(err: unknown): boolean {
  return errorName(err) === "TimeoutError";
}

/** True for a client-side abort propagated through the request signal. */
export function isAbortError(err: unknown): boolean {
  return errorName(err) === "AbortError";
}
