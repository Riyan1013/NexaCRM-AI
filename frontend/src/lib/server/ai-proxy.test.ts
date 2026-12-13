import { describe, expect, it } from "vitest";
import { NextRequest } from "next/server";
import {
  buildUpstreamHeaders,
  buildUpstreamUrl,
  isSameOrigin,
  isUnsafePathSegment,
  resolveAiRoute,
} from "./ai-proxy";

const UUID = "123e4567-e89b-42d3-a456-426614174000";
const OTHER_UUID = "223e4567-e89b-42d3-a456-426614174111";

describe("resolveAiRoute", () => {
  it("allows every documented AI path with its methods", () => {
    expect(resolveAiRoute(["status"])).toEqual({
      path: "status",
      methods: ["GET"],
    });
    expect(resolveAiRoute(["segments", "customers"])).toEqual({
      path: "segments/customers",
      methods: ["GET"],
    });
    expect(resolveAiRoute(["segments", "summary"])).toEqual({
      path: "segments/summary",
      methods: ["GET"],
    });
    expect(resolveAiRoute(["customers", UUID, "profile"])).toEqual({
      path: `customers/${UUID}/profile`,
      methods: ["GET"],
    });
    expect(resolveAiRoute(["customers", UUID, "insight"])).toEqual({
      path: `customers/${UUID}/insight`,
      methods: ["POST"],
    });
    expect(
      resolveAiRoute(["customers", UUID, "communication-options"]),
    ).toEqual({
      path: `customers/${UUID}/communication-options`,
      methods: ["GET"],
    });
    expect(resolveAiRoute(["communications"])).toEqual({
      path: "communications",
      methods: ["GET"],
    });
    expect(resolveAiRoute(["communications", "drafts"])).toEqual({
      path: "communications/drafts",
      methods: ["POST"],
    });
    expect(resolveAiRoute(["communications", UUID])).toEqual({
      path: `communications/${UUID}`,
      methods: ["GET", "PATCH"],
    });
    expect(
      resolveAiRoute(["communications", UUID, "transition"]),
    ).toEqual({
      path: `communications/${UUID}/transition`,
      methods: ["POST"],
    });
  });

  it("rejects unknown paths and non-UUID customer/communication ids", () => {
    expect(resolveAiRoute(["admin"])).toBeNull();
    expect(resolveAiRoute([])).toBeNull();
    expect(resolveAiRoute(["customers", "not-a-uuid", "profile"])).toBeNull();
    expect(resolveAiRoute(["customers", UUID, "unknown"])).toBeNull();
    expect(
      resolveAiRoute(["communications", UUID, "delete"]),
    ).toBeNull();
    expect(resolveAiRoute(["communications", OTHER_UUID, "transition", "x"])).toBeNull();
  });

  it("rejects traversal, encoded and malformed segments", () => {
    expect(resolveAiRoute(["..", "status"])).toBeNull();
    expect(resolveAiRoute([".", "status"])).toBeNull();
    expect(resolveAiRoute(["%2e%2e", "status"])).toBeNull();
    expect(resolveAiRoute(["customers%2F..", "status"])).toBeNull();
    expect(resolveAiRoute(["a/b"])).toBeNull();
    expect(resolveAiRoute(["a\\b"])).toBeNull();
    expect(resolveAiRoute(["a\u0000b"])).toBeNull();
    expect(resolveAiRoute([""])).toBeNull();
  });

  it("classifies unsafe segments", () => {
    for (const segment of ["", ".", "..", "a/b", "a\\b", "%2e", "a\u0007b"]) {
      expect(isUnsafePathSegment(segment)).toBe(true);
    }
    for (const segment of ["status", "customers", UUID, "communication-options"]) {
      expect(isUnsafePathSegment(segment)).toBe(false);
    }
  });
});

describe("buildUpstreamUrl", () => {
  it("joins the backend origin, AI path and query", () => {
    expect(buildUpstreamUrl("http://localhost:8000", "status")).toBe(
      "http://localhost:8000/api/v1/ai/status",
    );
    expect(buildUpstreamUrl("http://localhost:8000/", "status", "?page=2")).toBe(
      "http://localhost:8000/api/v1/ai/status?page=2",
    );
    expect(buildUpstreamUrl("http://backend.test", "segments/customers", "page=2")).toBe(
      "http://backend.test/api/v1/ai/segments/customers?page=2",
    );
    expect(buildUpstreamUrl("http://backend.test", "status", "?")).toBe(
      "http://backend.test/api/v1/ai/status",
    );
  });
});

describe("buildUpstreamHeaders", () => {
  it("attaches the key and accepted content type", () => {
    const headers = buildUpstreamHeaders("server-secret", "application/json");
    expect(headers.get("X-Sync-API-Key")).toBe("server-secret");
    expect(headers.get("Accept")).toBe("application/json");
    expect(headers.get("Content-Type")).toBe("application/json");
  });

  it("omits Content-Type for body-less requests", () => {
    const headers = buildUpstreamHeaders("server-secret", null);
    expect(headers.get("X-Sync-API-Key")).toBe("server-secret");
    expect(headers.get("Content-Type")).toBeNull();
  });
});

describe("isSameOrigin", () => {
  function request(headers: Record<string, string>): NextRequest {
    return new NextRequest("http://localhost:3000/api/ai/status", { headers });
  }

  it("accepts same-origin and origin-less requests", () => {
    expect(isSameOrigin(request({ host: "localhost:3000" }))).toBe(true);
    expect(
      isSameOrigin(
        request({ host: "localhost:3000", origin: "http://localhost:3000" }),
      ),
    ).toBe(true);
  });

  it("rejects cross-origin and malformed origins", () => {
    expect(
      isSameOrigin(
        request({ host: "localhost:3000", origin: "http://evil.test" }),
      ),
    ).toBe(false);
    expect(
      isSameOrigin(request({ host: "localhost:3000", origin: "not a url" })),
    ).toBe(false);
  });
});
