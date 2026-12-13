import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const backend = vi.hoisted(() => ({
  BACKEND_ORIGIN: "http://backend.test",
  getSyncApiKey: vi.fn((): string | null => "server-secret"),
}));

vi.mock("@/lib/server/backend", () => backend);

import { GET, PATCH, POST } from "./route";

const UUID = "123e4567-e89b-42d3-a456-426614174000";
const BASE = "http://localhost:3000";

function ctx(...path: string[]) {
  return { params: Promise.resolve({ path }) };
}

function request(
  path: string,
  init?: RequestInit & { signal?: AbortSignal },
) {
  return new NextRequest(`${BASE}${path}`, init);
}

type FetchHandler = (url: string, init: RequestInit) => Promise<Response>;

function stubFetch(handler: FetchHandler) {
  const fn = vi.fn(handler);
  vi.stubGlobal("fetch", fn as unknown as typeof fetch);
  return fn;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

beforeEach(() => {
  backend.getSyncApiKey.mockReset();
  backend.getSyncApiKey.mockReturnValue("server-secret");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("AI proxy route", () => {
  it("forwards an allowlisted GET, injects the key and preserves status/body", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({ enabled: true }));

    const res = await GET(request("/api/ai/status"), ctx("status"));

    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ enabled: true });
    expect(res.headers.get("cache-control")).toBe("no-store");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://backend.test/api/v1/ai/status");
    const headers = init.headers as Headers;
    expect(headers.get("X-Sync-API-Key")).toBe("server-secret");
    expect(headers.get("Accept")).toBe("application/json");
    expect(headers.get("Content-Type")).toBeNull();
  });

  it("never returns the API key to the caller", async () => {
    stubFetch(async () => jsonResponse({ enabled: true }));

    const res = await GET(request("/api/ai/status"), ctx("status"));
    const text = await res.text();

    expect(text).not.toContain("server-secret");
    expect(res.headers.get("x-sync-api-key")).toBeNull();
  });

  it("does not forward browser credentials", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({ ok: true }));

    await GET(
      request("/api/ai/status", {
        headers: {
          authorization: "Bearer browser-token",
          cookie: "session=abc",
        },
      }),
      ctx("status"),
    );

    const headers = fetchMock.mock.calls[0][1].headers as Headers;
    expect(headers.get("authorization")).toBeNull();
    expect(headers.get("cookie")).toBeNull();
  });

  it("rejects unknown paths without calling the backend", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({}));

    const res = await GET(request("/api/ai/admin"), ctx("admin"));

    expect(res.status).toBe(404);
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_not_found",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects traversal and encoded segments", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({}));

    for (const path of [
      ["..", "status"],
      ["%2e%2e", "status"],
      ["customers", "..", "insight"],
      [""],
    ]) {
      const res = await GET(request("/api/ai/.."), ctx(...path));
      expect(res.status).toBe(404);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a disallowed method with an Allow header", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({}));

    const res = await PATCH(
      request("/api/ai/status", {
        method: "PATCH",
        body: "{}",
        headers: { "content-type": "application/json" },
      }),
      ctx("status"),
    );

    expect(res.status).toBe(405);
    expect(res.headers.get("allow")).toBe("GET");
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_method_not_allowed",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects cross-origin POST/PATCH before touching the backend", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({}));

    const res = await POST(
      request(`/api/ai/customers/${UUID}/insight`, {
        method: "POST",
        body: "{}",
        headers: {
          "content-type": "application/json",
          origin: "http://evil.test",
          host: "localhost:3000",
        },
      }),
      ctx("customers", UUID, "insight"),
    );

    expect(res.status).toBe(403);
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_forbidden_origin",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("preserves an upstream error status, body and error code", async () => {
    const payload = {
      detail: "A win-back draft was created within the last seven days.",
      error_code: "cooldown_active",
    };
    stubFetch(async () => jsonResponse(payload, 409));

    const res = await POST(
      request("/api/ai/communications/drafts", {
        method: "POST",
        body: "{}",
        headers: { "content-type": "application/json" },
      }),
      ctx("communications", "drafts"),
    );

    expect(res.status).toBe(409);
    expect(await res.json()).toEqual(payload);
    expect(res.headers.get("cache-control")).toBe("no-store");
  });

  it("returns 503 when the server key is not configured", async () => {
    backend.getSyncApiKey.mockReturnValue(null);
    const fetchMock = stubFetch(async () => jsonResponse({}));

    const res = await GET(request("/api/ai/status"), ctx("status"));

    expect(res.status).toBe(503);
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_not_configured",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("maps an upstream timeout to 504", async () => {
    stubFetch(async () => {
      throw new DOMException("The operation timed out.", "TimeoutError");
    });

    const res = await GET(request("/api/ai/status"), ctx("status"));

    expect(res.status).toBe(504);
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_timeout",
    });
  });

  it("maps an unreachable backend to 502", async () => {
    stubFetch(async () => {
      throw new TypeError("fetch failed");
    });

    const res = await GET(request("/api/ai/status"), ctx("status"));

    expect(res.status).toBe(502);
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_unreachable",
    });
  });

  it("propagates client cancellation to the upstream request", async () => {
    const controller = new AbortController();
    let upstreamSignal: AbortSignal | undefined;

    stubFetch(
      (_url, init) =>
        new Promise<Response>((_resolve, reject) => {
          upstreamSignal = init.signal as AbortSignal;
          upstreamSignal.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          });
        }),
    );

    const pending = POST(
      request(`/api/ai/customers/${UUID}/insight`, {
        method: "POST",
        body: JSON.stringify({ force_refresh: true }),
        headers: { "content-type": "application/json" },
        signal: controller.signal,
      }),
      ctx("customers", UUID, "insight"),
    );

    while (!upstreamSignal) {
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
    controller.abort();

    const res = await pending;
    expect(upstreamSignal.aborted).toBe(true);
    expect(res.status).toBe(499);
    expect((await res.json()) as { error_code: string }).toMatchObject({
      error_code: "ai_proxy_aborted",
    });
  });

  it("forwards the query string and the JSON request body", async () => {
    const fetchMock = stubFetch(async () => jsonResponse({ ok: true }));

    await GET(
      request("/api/ai/segments/customers?page=2&flag=at_risk"),
      ctx("segments", "customers"),
    );
    expect(fetchMock.mock.calls[0][0]).toBe(
      "http://backend.test/api/v1/ai/segments/customers?page=2&flag=at_risk",
    );

    const body = JSON.stringify({ force_refresh: true });
    await POST(
      request(`/api/ai/customers/${UUID}/insight`, {
        method: "POST",
        body,
        headers: { "content-type": "application/json" },
      }),
      ctx("customers", UUID, "insight"),
    );

    const init = fetchMock.mock.calls[1][1];
    expect(init.body).toBe(body);
    expect((init.headers as Headers).get("Content-Type")).toBe(
      "application/json",
    );
  });
});
