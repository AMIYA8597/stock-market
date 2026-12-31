/**
 * Lightweight client-side observability and error correlation utilities.
 *
 * Keeps a bounded in-memory buffer of recent error reports so operators can
 * inspect failures without polluting console output or leaking secrets.
 */

export interface ClientErrorEvent {
  timestamp: string;
  source: string;
  message: string;
  requestId?: string;
  digest?: string;
  route?: string;
}

const MAX_EVENTS = 50;
const _recentEvents: ClientErrorEvent[] = [];

const SENSITIVE_RE = /(bearer\s+)[A-Za-z0-9._-]+|((?:password|token|secret|api_?key)=)[^&\s]+/gi;

export function scrubClientMessage(message: string): string {
  return message.replace(SENSITIVE_RE, "$1$2[REDACTED]").slice(0, 300);
}

/** Generate a compact, header-safe X-Request-ID matching backend validation. */
export function createRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `web_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`;
  }
  const rand = Math.random().toString(36).slice(2, 10);
  return `web_${Date.now().toString(36)}_${rand}`;
}

function randomHex(byteLength: number): string {
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    const bytes = new Uint8Array(byteLength);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  let out = "";
  while (out.length < byteLength * 2) {
    out += Math.floor(Math.random() * 16).toString(16);
  }
  return out.slice(0, byteLength * 2);
}

/** Generate a W3C Trace Context ``traceparent`` header and component IDs. */
export function createTraceparent(): { header: string; traceId: string; spanId: string } {
  let traceId = randomHex(16);
  if (/^0+$/.test(traceId)) traceId = `1${traceId.slice(1)}`;
  let spanId = randomHex(8);
  if (/^0+$/.test(spanId)) spanId = `1${spanId.slice(1)}`;
  return { header: `00-${traceId}-${spanId}-01`, traceId, spanId };
}

/** Parse a W3C ``traceparent`` header and return its 32-hex ``traceId``. */
export function parseTraceIdFromHeader(traceparent: string | null | undefined): string | undefined {
  if (!traceparent) return undefined;
  const match = /^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$/i.exec(
    traceparent.trim()
  );
  if (!match || !match[2] || /^0+$/.test(match[2])) return undefined;
  return match[2].toLowerCase();
}

export function extractRequestId(error: unknown): string | undefined {
  if (!error || typeof error !== "object") return undefined;
  const candidate = error as { requestId?: unknown; digest?: unknown };
  if (typeof candidate.requestId === "string" && candidate.requestId.trim()) {
    return candidate.requestId.trim();
  }
  if (typeof candidate.digest === "string" && candidate.digest.trim()) {
    return candidate.digest.trim();
  }
  return undefined;
}

export function reportClientError(
  error: unknown,
  context: { source: string; route?: string }
): ClientErrorEvent {
  const rawMessage =
    error instanceof Error
      ? error.message
      : typeof error === "string"
        ? error
        : "Unexpected client error";

  const event: ClientErrorEvent = {
    timestamp: new Date().toISOString(),
    source: context.source,
    message: scrubClientMessage(rawMessage),
    requestId: extractRequestId(error),
    digest:
      error && typeof error === "object" && typeof (error as { digest?: unknown }).digest === "string"
        ? (error as { digest: string }).digest
        : undefined,
    route:
      context.route ??
      (typeof window !== "undefined" ? window.location.pathname : undefined),
  };

  _recentEvents.push(event);
  if (_recentEvents.length > MAX_EVENTS) {
    _recentEvents.shift();
  }

  return event;
}

export function getRecentClientErrors(): ReadonlyArray<ClientErrorEvent> {
  return [..._recentEvents];
}

export function clearRecentClientErrors(): void {
  _recentEvents.length = 0;
}
