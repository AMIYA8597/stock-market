import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, fetchApi } from "@/lib/api-client";
import {
  clearRecentClientErrors,
  createRequestId,
  createTraceparent,
  getRecentClientErrors,
  parseTraceIdFromHeader,
  reportClientError,
  scrubClientMessage,
} from "@/lib/observability";

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({
    auth: {
      getSession: async () => ({ data: { session: null } }),
    },
  }),
}));

describe("frontend observability helpers", () => {
  beforeEach(() => {
    clearRecentClientErrors();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("creates header-safe request IDs", () => {
    const id = createRequestId();
    expect(id).toMatch(/^[A-Za-z0-9._-]{1,64}$/);
  });

  it("scrubs secrets from error messages", () => {
    const scrubbed = scrubClientMessage(
      "Failed with Bearer eyJhbGci.secret.sig and password=mysecret"
    );
    expect(scrubbed).not.toContain("eyJhbGci.secret.sig");
    expect(scrubbed).not.toContain("mysecret");
    expect(scrubbed).toContain("[REDACTED]");
  });

  it("stores bounded client error events with requestId correlation", () => {
    for (let i = 0; i < 60; i += 1) {
      reportClientError(new ApiError(503, "Unavailable", { request_id: `req_${i}` }), {
        source: "test_boundary",
        route: "/terminal",
      });
    }
    const events = getRecentClientErrors();
    expect(events).toHaveLength(50);
    expect(events[49]?.requestId).toBe("req_59");
    expect(events[49]?.route).toBe("/terminal");
  });

  it("propagates X-Request-ID and W3C traceparent headers and preserves traceId on ApiError", async () => {
    const tp = createTraceparent();
    expect(parseTraceIdFromHeader(tp.header)).toBe(tp.traceId);

    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      expect(headers["X-Request-ID"]).toMatch(/^[A-Za-z0-9._-]{1,64}$/);
      expect(headers["X-Correlation-ID"]).toBe(headers["X-Request-ID"]);
      expect(parseTraceIdFromHeader(headers["traceparent"])).toMatch(/^[0-9a-f]{32}$/);
      return new Response(JSON.stringify({ detail: "boom" }), {
        status: 503,
        statusText: "Service Unavailable",
        headers: {
          "content-type": "application/json",
          "x-request-id": "srv_trace_42",
          traceparent: "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchApi("/market/status")).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
      requestId: "srv_trace_42",
      traceId: "4bf92f3577b34da6a3ce929d0e0e4736",
    });
  });
});
