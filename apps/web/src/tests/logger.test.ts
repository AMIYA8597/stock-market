import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  clearLogContext,
  clearRecentLogs,
  createLogger,
  getRecentLogs,
  scrubLogData,
  scrubLogText,
  setLogContext,
  setLogSink,
  type StructuredLogEntry,
} from "@neuroquant/ui";

describe("structured JSON logger (@neuroquant/ui)", () => {
  const emitted: Array<{ entry: StructuredLogEntry; raw: string }> = [];

  beforeEach(() => {
    emitted.length = 0;
    clearRecentLogs();
    clearLogContext();
    setLogSink((entry, raw) => emitted.push({ entry, raw }));
  });

  afterEach(() => {
    setLogSink(null);
    clearLogContext();
  });

  it("emits valid single-line JSON with correlation and request IDs", () => {
    setLogContext({ requestId: "web_req_1", correlationId: "corr_99" });
    const log = createLogger("Terminal", "neuroquant-web");
    log.info("quote_loaded", { symbol: "RELIANCE.NS", latencyMs: 120 });

    expect(emitted).toHaveLength(1);
    const parsed = JSON.parse(emitted[0]!.raw) as StructuredLogEntry;
    expect(parsed.level).toBe("info");
    expect(parsed.service).toBe("neuroquant-web");
    expect(parsed.logger).toBe("Terminal");
    expect(parsed.message).toBe("quote_loaded");
    expect(parsed.request_id).toBe("web_req_1");
    expect(parsed.correlation_id).toBe("corr_99");
    expect(parsed.data).toEqual({ symbol: "RELIANCE.NS", latencyMs: 120 });
    expect(parsed.timestamp).toMatch(/^\d{4}-\d{2}-\d{2}T/);
  });

  it("scrubs secrets and PII from messages, nested objects, and errors", () => {
    const text =
      "Bearer secret.jwt.token email=alice@example.com phone=+919876543210 pan=ABCDE1234F";
    const scrubbed = scrubLogText(text);
    expect(scrubbed).not.toContain("secret.jwt.token");
    expect(scrubbed).not.toContain("alice@example.com");
    expect(scrubbed).not.toContain("9876543210");
    expect(scrubbed).not.toContain("ABCDE1234F");

    const data = scrubLogData({
      password: "pw",
      nested: { authorization: "Bearer xyz", email: "bob@example.com", ok: true },
    });
    expect(data).toEqual({
      password: "[REDACTED]",
      nested: { authorization: "[REDACTED]", email: "[REDACTED]", ok: true },
    });

    const log = createLogger("Auth");
    const err = new Error("Failed for carol@example.com with password=hunter2");
    (err as Error & { requestId?: string }).requestId = "srv_err_7";
    log.error("auth_failed", err, { email: "carol@example.com", step: "login" });

    expect(emitted).toHaveLength(1);
    const raw = emitted[0]!.raw;
    expect(raw).not.toContain("carol@example.com");
    expect(raw).not.toContain("hunter2");
    expect(emitted[0]!.entry.request_id).toBe("srv_err_7");
    expect(emitted[0]!.entry.data?.email).toBe("[REDACTED]");
    expect(getRecentLogs()).toHaveLength(1);
  });

  it("supports child loggers and caps buffered entries", () => {
    const child = createLogger("Parent").child("Child");
    for (let i = 0; i < 120; i += 1) {
      child.warn(`event_${i}`);
    }
    const recent = getRecentLogs();
    expect(recent).toHaveLength(100);
    expect(recent[99]?.logger).toBe("Parent.Child");
    expect(recent[99]?.message).toBe("event_119");
  });
});
