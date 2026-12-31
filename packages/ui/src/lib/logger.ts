/**
 * Centralized structured JSON logger for NeuroQuant frontend packages.
 *
 * Works across browser, Node SSR, and Next.js Edge Middleware.
 * Guarantees:
 * - Single-line JSON output with timestamp, level, service, logger, message
 * - Automatic correlation/request ID propagation
 * - Recursive secret and PII scrubbing (emails, phones, PAN, tokens, secrets)
 * - Bounded in-memory ring buffer for diagnostics
 * - Never calls console.log (uses stderr/stdout or warn/error sink internally)
 */

export type LogLevel = "debug" | "info" | "warn" | "error";

export interface StructuredLogEntry {
  timestamp: string;
  level: LogLevel;
  service: string;
  logger: string;
  message: string;
  request_id?: string;
  correlation_id?: string;
  trace_id?: string;
  span_id?: string;
  data?: Record<string, unknown>;
  error?: {
    name: string;
    message: string;
    stack?: string;
  };
}

export interface Logger {
  debug(message: string, data?: Record<string, unknown>): void;
  info(message: string, data?: Record<string, unknown>): void;
  warn(message: string, data?: Record<string, unknown>): void;
  error(message: string, errorOrData?: unknown, data?: Record<string, unknown>): void;
  child(name: string): Logger;
}

const LEVEL_RANK: Record<LogLevel, number> = {
  debug: 10,
  info: 20,
  warn: 30,
  error: 40,
};

const SENSITIVE_KEYS = new Set([
  "password",
  "passwd",
  "secret",
  "api_key",
  "apikey",
  "access_token",
  "refresh_token",
  "id_token",
  "token",
  "authorization",
  "cookie",
  "set_cookie",
  "dsn",
  "database_url",
  "redis_url",
  "client_secret",
  "webhook_secret",
  "key_secret",
  "private_key",
  "email",
  "user_email",
  "phone",
  "mobile",
  "phone_number",
  "otp",
  "pin",
  "pan",
  "aadhaar",
  "ssn",
  "credit_card",
  "card_number",
  "cvv",
  "x_metrics_token",
  "x_api_key",
]);

const BEARER_RE = /(\bbearer\s+)[^\s,;"']+/gi;
const KV_SECRET_RE =
  /((?:password|passwd|secret|api_?key|access_?token|refresh_?token|id_?token|token|dsn|client_?secret|webhook_?secret|key_?secret|private_?key|otp|pin|authorization|cookie)\s*[:=]\s*['"]?)[^\s,;"'&]+/gi;
const DSN_RE = /(postgres(?:ql)?(?:\+[^:\s]+)?:\/\/[^:\s/]+:)[^@\s/]+(@)/gi;
const EMAIL_RE = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;
const PAN_RE = /\b[A-Z]{5}[0-9]{4}[A-Z]\b/g;
const PHONE_RE = /(?<!\d)(?:\+91[\s-]?|0)?[6-9]\d{9}(?!\d)/g;

const MAX_BUFFER = 100;
const _recentLogs: StructuredLogEntry[] = [];
let _activeCorrelationId = "";
let _activeRequestId = "";
let _activeTraceId = "";
let _activeSpanId = "";
let _customSink: ((entry: StructuredLogEntry, serialized: string) => void) | null = null;

function normalizeKey(key: string): string {
  return key.trim().toLowerCase().replace(/-/g, "_");
}

/** Scrub secrets, tokens, emails, PAN, and phone numbers from free-form text. */
export function scrubLogText(input: string): string {
  if (!input) return input;
  return input
    .replace(BEARER_RE, "$1[REDACTED]")
    .replace(KV_SECRET_RE, "$1[REDACTED]")
    .replace(DSN_RE, "$1[REDACTED]$2")
    .replace(EMAIL_RE, "[REDACTED_EMAIL]")
    .replace(PAN_RE, "[REDACTED_PAN]")
    .replace(PHONE_RE, "[REDACTED_PHONE]");
}

/** Recursively scrub sensitive keys and string values from structured metadata. */
export function scrubLogData(value: unknown, depth = 0): unknown {
  if (depth > 6) return "[TRUNCATED]";
  if (typeof value === "string") return scrubLogText(value);
  if (value === null || value === undefined || typeof value === "number" || typeof value === "boolean") {
    return value;
  }
  if (value instanceof Error) {
    return serializeError(value);
  }
  if (Array.isArray(value)) {
    return value.map((item) => scrubLogData(item, depth + 1));
  }
  if (typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = SENSITIVE_KEYS.has(normalizeKey(k)) ? "[REDACTED]" : scrubLogData(v, depth + 1);
    }
    return out;
  }
  return scrubLogText(String(value));
}

function getRuntimeEnv(): Record<string, string | undefined> {
  const proc = (
    globalThis as { process?: { env?: Record<string, string | undefined> } }
  ).process;
  return proc?.env ?? {};
}

function serializeError(error: unknown): { name: string; message: string; stack?: string } {
  const isDev = getRuntimeEnv().NODE_ENV !== "production";
  if (error instanceof Error) {
    const out: { name: string; message: string; stack?: string } = {
      name: error.name || "Error",
      message: scrubLogText(error.message || "Unknown error").slice(0, 500),
    };
    if (isDev && error.stack) {
      out.stack = scrubLogText(error.stack).slice(0, 1200);
    }
    return out;
  }
  return {
    name: "NonError",
    message: scrubLogText(typeof error === "string" ? error : JSON.stringify(scrubLogData(error)) ?? String(error)).slice(0, 500),
  };
}

function resolveMinLevel(): LogLevel {
  const env = getRuntimeEnv();
  const envLevel = (env.NEXT_PUBLIC_LOG_LEVEL || env.LOG_LEVEL || "").toLowerCase();
  if (envLevel === "debug" || envLevel === "info" || envLevel === "warn" || envLevel === "error") {
    return envLevel;
  }
  return env.NODE_ENV === "production" ? "info" : "debug";
}

export function setLogContext(ctx: {
  requestId?: string;
  correlationId?: string;
  traceId?: string;
  spanId?: string;
}): void {
  if (ctx.requestId !== undefined) _activeRequestId = ctx.requestId;
  if (ctx.correlationId !== undefined) _activeCorrelationId = ctx.correlationId;
  if (ctx.traceId !== undefined) _activeTraceId = ctx.traceId;
  if (ctx.spanId !== undefined) _activeSpanId = ctx.spanId;
}

export function getLogContext(): {
  requestId: string;
  correlationId: string;
  traceId: string;
  spanId: string;
} {
  return {
    requestId: _activeRequestId,
    correlationId: _activeCorrelationId,
    traceId: _activeTraceId,
    spanId: _activeSpanId,
  };
}

export function clearLogContext(): void {
  _activeRequestId = "";
  _activeCorrelationId = "";
  _activeTraceId = "";
  _activeSpanId = "";
}

export function setLogSink(
  sink: ((entry: StructuredLogEntry, serialized: string) => void) | null
): void {
  _customSink = sink;
}

export function getRecentLogs(): ReadonlyArray<StructuredLogEntry> {
  return [..._recentLogs];
}

export function clearRecentLogs(): void {
  _recentLogs.length = 0;
}

function emit(entry: StructuredLogEntry): void {
  _recentLogs.push(entry);
  if (_recentLogs.length > MAX_BUFFER) {
    _recentLogs.shift();
  }

  const serialized = JSON.stringify(entry);
  if (_customSink) {
    _customSink(entry, serialized);
    return;
  }

  if (getRuntimeEnv().NODE_ENV === "test") {
    return;
  }

  if (entry.level === "error") {
    globalThis.console?.error(serialized);
  } else if (entry.level === "warn") {
    globalThis.console?.warn(serialized);
  } else {
    globalThis.console?.info(serialized);
  }
}

export function createLogger(name: string, service = "neuroquant-web"): Logger {
  const write = (
    level: LogLevel,
    message: string,
    errorOrData?: unknown,
    extraData?: Record<string, unknown>
  ): void => {
    if (LEVEL_RANK[level] < LEVEL_RANK[resolveMinLevel()]) {
      return;
    }

    let rawError: unknown;
    let rawData: Record<string, unknown> | undefined = extraData;

    if (level === "error" && errorOrData !== undefined) {
      if (
        errorOrData instanceof Error ||
        extraData !== undefined ||
        typeof errorOrData !== "object" ||
        errorOrData === null ||
        Array.isArray(errorOrData)
      ) {
        rawError = errorOrData;
      } else {
        rawData = errorOrData as Record<string, unknown>;
      }
    } else if (errorOrData && typeof errorOrData === "object" && !Array.isArray(errorOrData)) {
      rawData = errorOrData as Record<string, unknown>;
    }

    const rawReqId =
      rawData && typeof rawData.requestId === "string" ? rawData.requestId : undefined;
    const errReqId =
      rawError &&
      typeof rawError === "object" &&
      typeof (rawError as { requestId?: unknown }).requestId === "string"
        ? (rawError as { requestId: string }).requestId
        : undefined;
    const rawCorrId =
      rawData && typeof rawData.correlationId === "string" ? rawData.correlationId : undefined;

    const reqId: string | undefined = rawReqId || errReqId || _activeRequestId || undefined;
    const corrId: string | undefined = rawCorrId || _activeCorrelationId || reqId || undefined;

    const entry: StructuredLogEntry = {
      timestamp: new Date().toISOString(),
      level,
      service,
      logger: name,
      message: scrubLogText(message),
    };

    const traceId: string | undefined =
      (rawData && typeof rawData.traceId === "string" ? rawData.traceId : undefined) ||
      (rawError &&
      typeof rawError === "object" &&
      typeof (rawError as { traceId?: unknown }).traceId === "string"
        ? (rawError as { traceId: string }).traceId
        : undefined) ||
      _activeTraceId ||
      undefined;
    const spanId: string | undefined =
      (rawData && typeof rawData.spanId === "string" ? rawData.spanId : undefined) ||
      _activeSpanId ||
      undefined;

    if (reqId) entry.request_id = reqId;
    if (corrId) entry.correlation_id = corrId;
    if (traceId) entry.trace_id = traceId;
    if (spanId) entry.span_id = spanId;
    if (rawData && Object.keys(rawData).length > 0) {
      entry.data = scrubLogData(rawData) as Record<string, unknown>;
    }
    if (rawError !== undefined) {
      entry.error = serializeError(rawError);
    }

    emit(entry);
  };

  return {
    debug: (message, data) => write("debug", message, data),
    info: (message, data) => write("info", message, data),
    warn: (message, data) => write("warn", message, data),
    error: (message, errorOrData, data) => write("error", message, errorOrData, data),
    child: (childName) => createLogger(`${name}.${childName}`, service),
  };
}

export const logger = createLogger("app");
