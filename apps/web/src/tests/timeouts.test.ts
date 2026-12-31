import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({
    auth: {
      getSession: async () => ({ data: { session: { access_token: "test-token" } } }),
    },
  }),
}));

import { contractsApi } from "@/lib/contracts-api";
import { intelligenceApi } from "@/lib/intelligence-api";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

describe("API request timeout enforcement", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("passes an AbortSignal on contractsApi GET and DELETE calls", async () => {
    const seenSignals: Array<AbortSignal | undefined> = [];
    const seenHeaders: Headers[] = [];
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      seenSignals.push(init?.signal ?? undefined);
      seenHeaders.push(new Headers(init?.headers));
      return new Response(JSON.stringify({ indices: [] }), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    await contractsApi.getIndices();
    await contractsApi.deleteJournal("entry-1");

    expect(seenSignals).toHaveLength(2);
    expect(seenSignals[0]).toBeInstanceOf(AbortSignal);
    expect(seenSignals[1]).toBeInstanceOf(AbortSignal);
    for (const hdrs of seenHeaders) {
      expect(hdrs.get("X-Request-ID")).toMatch(/^web_/);
      expect(hdrs.get("X-Correlation-ID")).toBe(hdrs.get("X-Request-ID"));
      expect(hdrs.get("traceparent")).toMatch(/^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
    }
  });

  it("aborts hanging contractsApi requests after the timeout deadline", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(init.signal?.reason ?? new Error("aborted"));
          });
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const promise = contractsApi.getIndices();
    const expectation = expect(promise).rejects.toThrow(/timed out/i);
    await vi.advanceTimersByTimeAsync(15_001);
    await expectation;
  });

  it("passes an AbortSignal on intelligenceApi forecast calls", async () => {
    const seenSignals: Array<AbortSignal | undefined> = [];
    const seenHeaders: Headers[] = [];
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      seenSignals.push(init?.signal ?? undefined);
      seenHeaders.push(new Headers(init?.headers));
      return new Response(
        JSON.stringify({ symbol: "RELIANCE", generated_at: "2026-01-01T00:00:00Z", horizons: {} }),
        { status: 200 },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    await intelligenceApi.getForecast("RELIANCE");
    await intelligenceApi.getMultiHorizonForecast("RELIANCE");

    expect(seenSignals).toHaveLength(2);
    expect(seenSignals[0]).toBeInstanceOf(AbortSignal);
    expect(seenSignals[1]).toBeInstanceOf(AbortSignal);
    for (const hdrs of seenHeaders) {
      expect(hdrs.get("X-Request-ID")).toMatch(/^web_/);
      expect(hdrs.get("X-Correlation-ID")).toBe(hdrs.get("X-Request-ID"));
      expect(hdrs.get("traceparent")).toMatch(/^00-[0-9a-f]{32}-[0-9a-f]{16}-01$/);
    }
  });

  it("guards realtime WebSocket ticket fetch with an AbortController timeout", () => {
    const src = readFileSync(resolve(__dirname, "../lib/realtime.ts"), "utf-8");
    expect(src).toContain("ticketController = new AbortController()");
    expect(src).toContain("signal: ticketController.signal");
    expect(src).toContain("clearTimeout(ticketTimer)");
  });
});
