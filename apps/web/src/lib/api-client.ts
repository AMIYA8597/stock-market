/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unused-vars, prefer-const, react-hooks/exhaustive-deps, react/no-unescaped-entities, react/display-name */
import type {
  TokenResponse,
  UserProfile,
  Quote,
  HistoryResponse,
  ScreenerFilter,
  ScreenerResponse,
  Prediction,
  ModelEnsemble,
  Portfolio,
  RiskMetrics,
  OptimizeRequest,
  OptimizeResponse,
  BacktestConfig,
  BacktestResult,
  AlertDefinition,
  AlertEvent,
  ResearchReport,
  RegimeData,
  CorrelationNode,
  CorrelationEdge,
  SignalResponse,
  SearchResponse,
  UniverseResponse,
} from "@neuroquant/types";
import { getApiBaseUrl } from "@/lib/runtime-config";
import {
  createRequestId,
  createTraceparent,
  parseTraceIdFromHeader,
} from "@/lib/observability";
import { createClient } from './supabase/client';
import { z } from "zod";

const API_BASE = getApiBaseUrl();
const API_PREFIX = "/api/v1";

type UnknownRecord = Record<string, unknown>;

export class ApiError extends Error {
  public readonly requestId?: string;
  public readonly traceId?: string;
  constructor(
    public status: number,
    public statusText: string,
    public body: unknown,
    requestId?: string,
    traceId?: string
  ) {
    const bodyObj = body as Record<string, any>;
    const detailMessage = bodyObj?.error?.message || bodyObj?.detail?.message || bodyObj?.detail || statusText;
    super(typeof detailMessage === "string" ? detailMessage : `API Error ${status}: ${statusText}`);
    this.name = "ApiError";
    this.requestId =
      requestId ||
      (typeof bodyObj?.request_id === "string" ? bodyObj.request_id : undefined);
    this.traceId = traceId;
  }
}

let _cachedSessionToken: { token: string | undefined; expiresAt: number } = { token: undefined, expiresAt: 0 };

export function clearSessionTokenCache(): void {
  _cachedSessionToken = { token: undefined, expiresAt: 0 };
}

/**
 * Shared authenticated fetch wrapper returning the raw Response.
 * Attaches Supabase bearer token (cached 10s), request/correlation/trace headers,
 * credentials: "include", and AbortController timeout protection.
 */
export async function fetchAuthenticated(
  path: string,
  options: RequestInit & { timeoutMs?: number } = {}
): Promise<Response> {
  const { timeoutMs = 15000, ...init } = options;
  const url = `${API_BASE}${API_PREFIX}${path}`;

  let token: string | undefined;
  const now = Date.now();
  const canUseCache = typeof window !== "undefined";
  if (canUseCache && _cachedSessionToken.token && now < _cachedSessionToken.expiresAt) {
    token = _cachedSessionToken.token;
  } else {
    try {
      const supabase = createClient();
      const { data: { session } } = await supabase.auth.getSession();
      token = session?.access_token;
      if (canUseCache) {
        _cachedSessionToken = { token, expiresAt: now + 10_000 };
      }
    } catch {
      token = undefined;
    }
  }

  const headers: Record<string, string> = {
    ...(init.body && !(init.headers as Record<string, string> | undefined)?.["Content-Type"]
      ? { "Content-Type": "application/json" }
      : {}),
    ...(init.headers as Record<string, string>),
  };
  const requestId = headers["X-Request-ID"] || createRequestId();
  headers["X-Request-ID"] = requestId;
  headers["X-Correlation-ID"] = headers["X-Correlation-ID"] || requestId;
  const trace = headers["traceparent"]
    ? {
        header: headers["traceparent"],
        traceId: parseTraceIdFromHeader(headers["traceparent"]) ?? "",
      }
    : createTraceparent();
  headers["traceparent"] = trace.header;

  if (token && !headers["Authorization"]) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  const controller = new AbortController();
  let timedOut = false;
  const timeout = setTimeout(() => {
    timedOut = true;
    controller.abort(new Error(`Request timed out after ${timeoutMs}ms`));
  }, timeoutMs);
  const abortFromCaller = () => controller.abort(init.signal?.reason);
  if (init.signal?.aborted) {
    clearTimeout(timeout);
    const abortErr = new Error("The request was aborted.");
    abortErr.name = "AbortError";
    throw abortErr;
  }
  init.signal?.addEventListener("abort", abortFromCaller, { once: true });

  try {
    return await fetch(url, {
      ...init,
      credentials: init.credentials ?? "include",
      headers,
      signal: controller.signal,
    });
  } catch (error) {
    if (timedOut) {
      throw new ApiError(
        408,
        "Request Timeout",
        {
          detail: `The request to ${path} timed out after ${Math.round(timeoutMs / 1000)} seconds`,
        },
        requestId,
        trace.traceId || undefined
      );
    }
    throw error;
  } finally {
    clearTimeout(timeout);
    init.signal?.removeEventListener("abort", abortFromCaller);
  }
}

export async function fetchApi<T>(
  path: string,
  options: RequestInit & { timeoutMs?: number } = {}
): Promise<T> {
  const response = await fetchAuthenticated(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers as Record<string, string>),
    },
  });

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const respRequestId = response.headers.get("x-request-id") || undefined;
    const respTraceId = parseTraceIdFromHeader(response.headers.get("traceparent")) || undefined;
    throw new ApiError(response.status, response.statusText, body, respRequestId, respTraceId);
  }

  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

// ─── Auth ────────────────────────────────────────────

export const authApi = {
  getProfile(): Promise<UserProfile> {
    return fetchApi("/users/profile");
  },
  // Three possible 201 bodies:
  //  - TokenResponse: auto-verified and signed in (no SendGrid configured)
  //  - { login_required: true }: account created, auto sign-in failed -> go to login
  //  - { email, message }: OTP sent, verify on the register page
  register(data: { email: string; password: string; full_name?: string }): Promise<
    | TokenResponse
    | { status: "created"; login_required: true; message: string }
    | { email: string; message: string }
  > {
    return fetchApi("/auth/register", {
      method: "POST",
      credentials: "include",
      body: JSON.stringify(data),
    });
  },
  login(data: { email: string; password: string }): Promise<TokenResponse> {
    return fetchApi("/auth/login", {
      method: "POST",
      credentials: "include",
      body: JSON.stringify(data),
    });
  },
  verifySignupOtp(data: { email: string; otp: string; password: string }): Promise<TokenResponse> {
    return fetchApi("/auth/verify-signup-otp", {
      method: "POST",
      credentials: "include",
      body: JSON.stringify(data),
    });
  },
  logout(): Promise<void> {
    return fetchApi("/auth/logout", {
      method: "POST",
      credentials: "include",
    });
  },
  resendOtp(data: { email: string; purpose: "signup" | "password_reset" }): Promise<{ message: string }> {
    return fetchApi("/auth/resend-otp", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },
  forgotPassword(email: string): Promise<{ message: string }> {
    return fetchApi("/auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email }),
    });
  },
  resetPassword(data: { email: string; otp: string; new_password: string }): Promise<{ message: string }> {
    return fetchApi("/auth/reset-password", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },
};

export const usersApi = {
  getProfile(): Promise<{ id: string; email: string; full_name: string | null; role: string; is_active: boolean }> {
    return fetchApi("/users/profile");
  },
  updateProfile(full_name: string): Promise<{ id: string; email: string; full_name: string | null; role: string; is_active: boolean }> {
    return fetchApi("/users/profile", {
      method: "PATCH",
      body: JSON.stringify({ full_name }),
    });
  },
};

export const adminApi = {
  listUsers(limit = 50, offset = 0): Promise<Array<{ id: string; email: string; full_name: string | null; role: string; is_active: boolean }>> {
    return fetchApi(`/admin/users?limit=${limit}&offset=${offset}`);
  },
  updateUserRole(userId: string, role: "USER" | "ADMIN"): Promise<{ id: string; email: string; full_name: string | null; role: string; is_active: boolean }> {
    return fetchApi(`/admin/users/${encodeURIComponent(userId)}/role`, {
      method: "PATCH",
      body: JSON.stringify({ role }),
    });
  },
  getContent(limit = 50, offset = 0): Promise<{ posts: Array<{ id: string; slug: string; title: string; status: string }> }> {
    return fetchApi(`/admin/content?limit=${limit}&offset=${offset}`);
  },
};

export interface OrganizationSummary {
  id: string;
  name: string;
  slug: string;
  role: string;
}

export interface OrgInvitation {
  id: string;
  email: string;
  role: string;
  status: "pending" | "accepted" | "revoked" | "expired" | string;
  expires_at: string;
  created_at: string | null;
}

export interface CreatedInvitation {
  success: boolean;
  message: string;
  invitation_id: string;
  email_sent: boolean;
  token: string;
  expires_at: string;
}

/** Roles the backend accepts for an invitation (OWNER only by an owner). */
export const INVITABLE_ROLES = ["VIEWER", "ANALYST", "RESEARCHER", "TRADER", "BILLING_ADMIN", "ADMIN"] as const;

// Invitation endpoints are scoped to the organization named in the URL, and the
// backend checks it against the active organization, so send it explicitly.
const orgHeaders = (orgId: string) => ({ "X-Organization-ID": orgId });

export const organizationsApi = {
  list(): Promise<OrganizationSummary[]> {
    return fetchApi("/organizations");
  },
  listInvitations(orgId: string): Promise<OrgInvitation[]> {
    return fetchApi(`/organizations/${encodeURIComponent(orgId)}/invitations`, {
      headers: orgHeaders(orgId),
    });
  },
  invite(orgId: string, email: string, role: string): Promise<CreatedInvitation> {
    return fetchApi(`/organizations/${encodeURIComponent(orgId)}/invitations`, {
      method: "POST",
      headers: orgHeaders(orgId),
      body: JSON.stringify({ email, role }),
    });
  },
  revokeInvitation(orgId: string, invitationId: string): Promise<{ success: boolean; status: string }> {
    return fetchApi(
      `/organizations/${encodeURIComponent(orgId)}/invitations/${encodeURIComponent(invitationId)}`,
      { method: "DELETE", headers: orgHeaders(orgId) },
    );
  },
  acceptInvitation(token: string): Promise<{ success: boolean; organization_id: string; role: string }> {
    return fetchApi("/organizations/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ token }),
    });
  },
};

export const blogApi = {
  listPosts(limit = 20, offset = 0): Promise<{ items: Array<{ slug: string; title: string; excerpt: string; published_at: string | null }> }> {
    return fetchApi(`/blog/posts?limit=${limit}&offset=${offset}`);
  },
  getPost(slug: string): Promise<{ slug: string; title: string; excerpt: string; content: string; status: string; published_at: string | null }> {
    return fetchApi(`/blog/posts/${encodeURIComponent(slug)}`);
  },
};

export const notificationsApi = {
  list(limit = 50, offset = 0): Promise<{ items: Array<{ id: string; title: string; message: string; level: string; is_read: boolean; created_at: string }> }> {
    return fetchApi(`/notifications?limit=${limit}&offset=${offset}`);
  },
  markRead(notificationId: string): Promise<{ status: string }> {
    return fetchApi(`/notifications/${encodeURIComponent(notificationId)}/read`, { method: "POST" });
  },
};

export const paymentsApi = {
  getPlans(): Promise<{ items: Array<{ id: string; name: string; description: string; price_inr: string; features: string[] }> }> {
    return fetchApi("/payments/plans");
  },
  async createIntent(data: { plan_id: string }): Promise<{ intent_id: string; provider_order_id: string; status: string; is_test_mode: boolean }> {
    const idem = typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `idem-${Date.now()}`;
    return fetchApi("/payments/intents", {
      method: "POST",
      headers: { "Idempotency-Key": idem },
      body: JSON.stringify(data),
    });
  },
  confirmIntent(intent_id: string, razorpay_payment_id: string, razorpay_signature?: string): Promise<{ intent_id: string; status: string; completed_at: string | null }> {
    return fetchApi("/payments/confirm", {
      method: "POST",
      body: JSON.stringify({ intent_id, razorpay_payment_id, razorpay_signature }),
    });
  },
  getSubscription(): Promise<{ id: string; status: string; plan_name: string; current_period_end: string | null; cancel_at_period_end: boolean } | null> {
    return fetchApi("/payments/subscription");
  },
  cancelSubscription(): Promise<{ status: string; current_period_end: string | null }> {
    return fetchApi("/payments/cancel-subscription", {
      method: "POST"
    });
  },
};

// ─── Market Data ────────────────────────────────────

const normalizeInterval = (interval: string): string => {
  const map: Record<string, string> = {
    "1M": "1m",
    "3M": "3m",
    "5M": "5m",
    "10M": "10m",
    "15M": "15m",
    "30M": "30m",
    "45M": "45m",
    "1H": "1h",
    "2H": "2h",
    "4H": "4h",
    "1D": "1d",
    "1W": "1w",
    "1MO": "1mo",
  };
  const upper = interval.toUpperCase();
  return map[upper] ?? interval.toLowerCase();
};

const numberOrNull = z.preprocess((val) => {
  if (typeof val === 'number') return val;
  if (typeof val === 'string' && val.trim() !== '') {
    const parsed = Number(val);
    if (!isNaN(parsed)) return parsed;
  }
  return null;
}, z.number().nullable());

const mapQuote = (raw: UnknownRecord): Quote => {
  const price = numberOrNull.parse(raw.price);
  const change = numberOrNull.parse(raw.change);
  const changePct = numberOrNull.parse(raw.change_percent !== undefined ? raw.change_percent : raw.change_pct);
  const symbol = typeof raw.symbol === "string" ? raw.symbol : typeof raw.ticker === "string" ? raw.ticker : "UNKNOWN";

  return {
    symbol,
    price: price as any,
    change: change as any,
    change_percent: changePct as any,
    volume: numberOrNull.parse(raw.volume) as any,
    high: numberOrNull.parse(raw.high !== undefined ? raw.high : raw.high_52w) ?? (null as any),
    low: numberOrNull.parse(raw.low !== undefined ? raw.low : raw.low_52w) ?? (null as any),
    open: numberOrNull.parse(raw.open) ?? (null as any),
    previous_close: numberOrNull.parse(raw.previous_close) ?? (null as any),
    timestamp: typeof raw.timestamp === "string" ? raw.timestamp : "",
    source: typeof raw.source === "string" ? raw.source : undefined,
  };
};

const mapHistory = (raw: UnknownRecord): HistoryResponse => {
  const rawBars = Array.isArray(raw.bars)
    ? (raw.bars as UnknownRecord[])
    : Array.isArray(raw.data)
      ? (raw.data as UnknownRecord[])
      : [];

  const validBars = rawBars.map((bar) => {
    let timestamp = "";
    if (typeof bar.timestamp === "string") {
      timestamp = bar.timestamp;
    } else if (typeof bar.time === "string") {
      timestamp = bar.time;
    } else if (typeof bar.time === "number") {
      timestamp = new Date(bar.time * 1000).toISOString();
    } else if (typeof bar.timestamp === "number") {
      timestamp = new Date(bar.timestamp * 1000).toISOString();
    }

    const tsNum = new Date(timestamp).getTime();
    if (isNaN(tsNum)) return null;

    return {
      timestamp,
      _tsNum: tsNum, // temporary numeric value for sorting and deduplication
      open: numberOrNull.parse(bar.open) as any,
      high: numberOrNull.parse(bar.high) as any,
      low: numberOrNull.parse(bar.low) as any,
      close: numberOrNull.parse(bar.close) as any,
      volume: numberOrNull.parse(bar.volume) as any,
      adjusted_close: bar.adjusted_close !== undefined && bar.adjusted_close !== null
        ? numberOrNull.parse(bar.adjusted_close) as any
        : undefined,
    };
  }).filter((b) => b !== null);

  // Sort ascending by time
  validBars.sort((a, b) => (a as any)._tsNum - (b as any)._tsNum);

  // De-duplicate exactly identical timestamps (last one wins)
  const dedupedMap = new Map();
  for (const b of validBars) {
    dedupedMap.set((b as any)._tsNum, b);
  }
  
  const finalBars = Array.from(dedupedMap.values()).map(({ _tsNum, ...rest }: any) => rest);

  return {
    symbol: typeof raw.symbol === "string" ? raw.symbol : "UNKNOWN",
    interval: typeof raw.interval === "string" ? raw.interval : "1d",
    bars: finalBars,
    count: (numberOrNull.parse(raw.count) ?? finalBars.length) as any,
    source: typeof raw.source === "string" ? raw.source : undefined,
  };
};

export const marketApi = {
  getQuote(symbol: string): Promise<Quote> {
    return fetchApi<UnknownRecord>(`/market/quote/${encodeURIComponent(symbol)}`).then(
      mapQuote
    );
  },
  getZones(symbol: string): Promise<any> {
    return fetchApi(`/market/zones/${encodeURIComponent(symbol)}`);
  },
  getPatterns(symbol: string): Promise<any> {
    return fetchApi(`/market/patterns/${encodeURIComponent(symbol)}`);
  },

  getHistory(
    symbol: string,
    interval: string = "1D",
    start?: string,
    end?: string,
    period?: string
  ): Promise<HistoryResponse> {
    const normalizedInterval = normalizeInterval(interval);
    const params = new URLSearchParams({ interval: normalizedInterval });
    if (start) params.set("start", start);
    if (end) params.set("end", end);
    if (period) params.set("period", period);
    return fetchApi<UnknownRecord>(
      `/market/history/${encodeURIComponent(symbol)}?${params.toString()}`
    ).then(mapHistory);
  },

  async getQuotes(symbols: string[]): Promise<Quote[]> {
    if (!symbols.length) return [];
    try {
      const res = await fetchApi<unknown>(
        `/market/quotes?symbols=${encodeURIComponent(symbols.join(","))}`
      );
      if (Array.isArray(res)) {
        return res.map((q) => mapQuote(q as UnknownRecord));
      }
      if (res && typeof res === "object") {
        const obj = res as Record<string, unknown>;
        if (Array.isArray(obj.quotes)) {
          return obj.quotes.map((q) => mapQuote(q as UnknownRecord));
        }
        return Object.values(obj).map((q) => mapQuote(q as UnknownRecord));
      }
    } catch {
      // Fallback to individual fetches if batch query fails
    }
    const settled = await Promise.allSettled(
      symbols.map((symbol) => marketApi.getQuote(symbol))
    );
    return settled
      .filter((result): result is PromiseFulfilledResult<Quote> => result.status === "fulfilled")
      .map((result) => result.value);
  },

  getUniverse(limit = 50, offset = 0): Promise<UniverseResponse> {
    return fetchApi<UniverseResponse>(`/market/universe?limit=${limit}&offset=${offset}`);
  },

  getStatus(): Promise<{ market_open: boolean; next_open: string; next_close: string | null }> {
    return fetchApi<{ market_open: boolean; next_open: string; next_close: string | null }>("/market/status");
  },

  search(query: string, signal?: AbortSignal): Promise<SearchResponse> {
    return fetchApi<SearchResponse>(
      `/market/search?q=${encodeURIComponent(query)}`,
      signal ? { signal } : undefined,
    );
  },
};

// ─── Screener ───────────────────────────────────────

export const screenerApi = {
  search(filters: Partial<ScreenerFilter>): Promise<ScreenerResponse> {
    const cleanFilters: Record<string, unknown> = {};
    if (filters.asset_class !== undefined) cleanFilters.asset_class = filters.asset_class;
    if (filters.exchange !== undefined) cleanFilters.exchange = filters.exchange;
    if (filters.min_market_cap !== undefined) cleanFilters.min_market_cap = filters.min_market_cap;
    if (filters.max_market_cap !== undefined) cleanFilters.max_market_cap = filters.max_market_cap;
    if (filters.rsi_min !== undefined) cleanFilters.rsi_min = filters.rsi_min;
    if (filters.rsi_max !== undefined) cleanFilters.rsi_max = filters.rsi_max;
    if (filters.above_sma_200 !== undefined) cleanFilters.above_sma_200 = filters.above_sma_200;
    if (filters.volume_surge !== undefined) cleanFilters.volume_surge = filters.volume_surge;
    if (filters.ml_confidence_min !== undefined) cleanFilters.ml_confidence_min = filters.ml_confidence_min;

    const payload = {
      exchange: [filters.exchange ?? "NSE"],
      filters: cleanFilters,
      sort_by: filters.sort_by ?? "sharpe_21d",
      limit: filters.limit ?? 50,
    };

    return fetchApi<UnknownRecord>("/screener/run", {
      method: "POST",
      body: JSON.stringify(payload),
    }).then((raw) => {
      const rawResults = Array.isArray(raw.results)
        ? (raw.results as UnknownRecord[])
        : [];

      const results = rawResults.map((item) => {
        const symbol =
          typeof item.ticker === "string"
            ? item.ticker
            : typeof item.symbol === "string"
              ? item.symbol
              : "UNKNOWN";

        const price = numberOrNull.parse(item.price);
        const changePercent = numberOrNull.parse(item.change_pct ?? item.change_percent ?? item.sharpe_21d);
        const volume = numberOrNull.parse(item.volume ?? item.volume_ratio);
        const marketCap = numberOrNull.parse(item.market_cap);
        const rsi = numberOrNull.parse(item.rsi);
        const mlSignal = typeof item.signal_direction === "string" ? item.signal_direction : typeof item.signal === "string" ? item.signal : null;
        const mlConfidence = numberOrNull.parse(item.signal_confidence ?? item.ml_confidence);

        return {
          symbol,
          name: typeof item.name === "string" ? item.name : symbol,
          asset_class: typeof item.asset_type === "string" ? item.asset_type : "equity",
          exchange: typeof item.exchange === "string" ? item.exchange : "NSE",
          sector: typeof item.sector === "string" ? item.sector : null,
          price: price as any,
          change_percent: changePercent as any,
          volume: volume as any,
          market_cap: marketCap as any,
          rsi: rsi as any,
          ml_signal: mlSignal,
          ml_confidence: mlConfidence as any,
        };
      });

      const total =
        typeof raw.total_matched === "number"
          ? raw.total_matched
          : results.length;

      return {
        results,
        total,
        limit: payload.limit,
        offset: filters.offset ?? 0,
      };
    });
  },

  getPresets(): Promise<Array<{ name: string; description: string; filters_json: Record<string, unknown> }>> {
    return fetchApi<Array<{ name: string; description: string; filters_json: Record<string, unknown> }>>("/screener/presets");
  },
};

// ─── Predictions ────────────────────────────────────

export const predictionsApi = {
  getLatest(symbol: string): Promise<Prediction> {
    return fetchApi(`/predictions/latest/${encodeURIComponent(symbol)}`);
  },

  getEnsemble(symbol: string): Promise<ModelEnsemble> {
    return fetchApi(`/predictions/ensemble/${encodeURIComponent(symbol)}`);
  },

  getHistory(
    symbol: string,
    model?: string
  ): Promise<Prediction[]> {
    const params = model ? `?model=${encodeURIComponent(model)}` : "";
    return fetchApi(
      `/predictions/history/${encodeURIComponent(symbol)}${params}`
    );
  },
};

// ─── Portfolio ──────────────────────────────────────


export interface PortfolioPerformancePointView {
  date: string;
  portfolio_value: number;
  benchmark_value: number | null;
  daily_return: number;
  benchmark_return: number | null;
}

export interface PortfolioPerformance {
  series: PortfolioPerformancePointView[];
  start_date: string;
  end_date: string;
  total_return: number;
  benchmark_return: number | null;
  excess_return: number | null;
  benchmark_symbol: string;
  benchmark_available: boolean;
}

/** Number from a JSON number or numeric string; null for null/empty/non-numeric. */
export function toNumberOrNull(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

export const portfolioApi = {
  list(): Promise<Portfolio[]> {
    return fetchApi("/portfolio");
  },

  get(id: number): Promise<Portfolio> {
    return fetchApi(`/portfolio/${id}`);
  },

  getPerformance(): Promise<PortfolioPerformance> {
    // Decimals arrive as JSON strings; benchmark fields are null when the
    // benchmark history was unavailable (never a placeholder value).
    return fetchApi<UnknownRecord>("/portfolio/performance").then((raw) => ({
      series: (Array.isArray(raw.series) ? (raw.series as UnknownRecord[]) : []).map((p) => ({
        date: String(p.date ?? ""),
        portfolio_value: toNumberOrNull(p.portfolio_value) ?? 0,
        benchmark_value: toNumberOrNull(p.benchmark_value),
        daily_return: toNumberOrNull(p.daily_return) ?? 0,
        benchmark_return: toNumberOrNull(p.benchmark_return),
      })),
      start_date: String(raw.start_date ?? ""),
      end_date: String(raw.end_date ?? ""),
      total_return: toNumberOrNull(raw.total_return) ?? 0,
      benchmark_return: toNumberOrNull(raw.benchmark_return),
      excess_return: toNumberOrNull(raw.excess_return),
      benchmark_symbol: typeof raw.benchmark_symbol === "string" ? raw.benchmark_symbol : "^NSEI",
      benchmark_available: raw.benchmark_available !== false,
    }));
  },


  create(data: {
    name: string;
    description?: string;
    initial_capital?: number;
  }): Promise<Portfolio> {
    return fetchApi("/portfolio", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  addHolding(
    portfolioId: number,
    data: { symbol: string; quantity: number; avg_cost: number }
  ): Promise<Portfolio> {
    return fetchApi(`/portfolio/${portfolioId}/holdings`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  getRisk(portfolioId: number): Promise<RiskMetrics & { benchmark_available: boolean }> {
    // The backend sends Decimals as strings ("1.25"); without converting them
    // Number.isFinite()/typeof checks in the UI rejected every value and the
    // Sharpe/Sortino/Beta tiles always showed "--".
    return fetchApi<UnknownRecord>(`/portfolio/${portfolioId}/risk-metrics`).then((raw) => ({
      var_95: toNumberOrNull(raw.var_95) ?? 0,
      var_99: toNumberOrNull(raw.var_99) ?? 0,
      cvar_95: toNumberOrNull(raw.cvar_95) ?? 0,
      max_drawdown: toNumberOrNull(raw.max_drawdown) ?? 0,
      sharpe_ratio: toNumberOrNull(raw.sharpe_ratio),
      sortino_ratio: toNumberOrNull(raw.sortino_ratio),
      beta: toNumberOrNull(raw.beta),
      alpha: toNumberOrNull(raw.alpha),
      correlation_matrix: null,
      benchmark_available: raw.benchmark_available !== false,
    }));
  },

  optimize(data: OptimizeRequest): Promise<OptimizeResponse> {
    return fetchApi("/portfolio/optimize", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },
};

// ─── Backtesting ────────────────────────────────────

export const backtestApi = {
  run(config: BacktestConfig): Promise<BacktestResult> {
    return fetchApi("/backtest/run", {
      method: "POST",
      body: JSON.stringify(config),
    });
  },
};

// ─── Alerts ─────────────────────────────────────────

export const alertsApi = {
  list(limit = 50, offset = 0): Promise<AlertDefinition[]> {
    return fetchApi<{ alerts: UnknownRecord[]; total_count: number }>(
      `/alerts?limit=${limit}&offset=${offset}`,
    ).then((res) =>
      (res.alerts ?? []).map((raw, index) => {
        const symbol =
          typeof raw.symbol === "string" ? raw.symbol : null;
        const alertTypeRaw =
          typeof raw.alert_type === "string" ? raw.alert_type.toLowerCase() : "price";
        const normalizedType: AlertDefinition["alert_type"] =
          alertTypeRaw === "technical" ||
          alertTypeRaw === "ml_signal" ||
          alertTypeRaw === "sentiment" ||
          alertTypeRaw === "anomaly" ||
          alertTypeRaw === "news"
            ? alertTypeRaw
            : "price";

        return {
          id: typeof raw.id === "string" ? raw.id : `alert-${index + 1}`,
          name: typeof raw.name === "string" ? raw.name : `${symbol ?? "MARKET"} ${normalizedType}`,
          symbol,
          alert_type: normalizedType,
          conditions:
            raw.conditions && typeof raw.conditions === "object"
              ? (raw.conditions as Record<string, unknown>)
              : {},
          channels: ["in_app"],
          cooldown_minutes:
            typeof raw.cooldown_minutes === "number" ? raw.cooldown_minutes : 15,
          is_active: typeof raw.is_active === "boolean" ? raw.is_active : true,
          times_triggered:
            typeof raw.times_triggered === "number" ? raw.times_triggered : 0,
          last_triggered_at:
            typeof raw.last_triggered_at === "string" ? raw.last_triggered_at : null,
          created_at:
            typeof raw.created_at === "string" ? raw.created_at : new Date().toISOString(),
        };
      })
    );
  },

  create(data: Omit<AlertDefinition, "id" | "times_triggered" | "last_triggered_at" | "created_at">): Promise<AlertDefinition> {
    // The backend evaluates only PRICE_ABOVE / PRICE_BELOW / PERCENT_UP /
    // PERCENT_DOWN with a positive threshold. The condition is sent as-is so
    // an alert is never silently turned into one that cannot fire.
    const conditions = (data.conditions ?? {}) as { condition?: unknown; threshold?: unknown };
    const backendPayload = {
      symbol: data.symbol,
      alert_type: typeof conditions.condition === "string" ? conditions.condition : "PRICE_ABOVE",
      threshold: Number(conditions.threshold),
    };

    return fetchApi("/alerts", {
      method: "POST",
      body: JSON.stringify(backendPayload),
    });
  },

  update(
    id: string,
    data: Partial<AlertDefinition>
  ): Promise<AlertDefinition> {
    const backendPayload: Record<string, unknown> = {};
    if (data.is_active !== undefined) {
      backendPayload.enabled = data.is_active;
    }
    if (data.name !== undefined) {
      backendPayload.name = data.name;
    }
    if (data.cooldown_minutes !== undefined) {
      backendPayload.cooldown_minutes = data.cooldown_minutes;
    }
    if (data.conditions !== undefined) {
      backendPayload.conditions = data.conditions;
    }
    return fetchApi(`/alerts/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(backendPayload),
    });
  },

  delete(id: string): Promise<void> {
    return fetchApi(`/alerts/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  getHistory(limit = 20, offset = 0): Promise<AlertEvent[]> {
    const params = `?limit=${limit}&offset=${offset}`;
    return fetchApi<UnknownRecord[]>(`/alerts/history${params}`).then((rawItems) =>
      rawItems.map((raw, index) => {
        const alertTypeRaw =
          typeof raw.alert_type === "string" ? raw.alert_type.toLowerCase() : "price";
        const normalizedType: AlertEvent["alert_type"] =
          alertTypeRaw === "technical" ||
          alertTypeRaw === "ml_signal" ||
          alertTypeRaw === "sentiment" ||
          alertTypeRaw === "anomaly" ||
          alertTypeRaw === "news"
            ? alertTypeRaw
            : "price";

        const severityRaw = typeof raw.severity === "number" ? raw.severity : 2;
        const severity = Math.max(1, Math.min(5, Math.round(severityRaw))) as AlertEvent["severity"];

        return {
          id: typeof raw.id === "string" ? raw.id : `event-${index + 1}`,
          alert_id:
            typeof raw.alert_id === "string" ? raw.alert_id : `alert-${index + 1}`,
          alert_name:
            typeof raw.alert_name === "string" ? raw.alert_name : "Market Alert",
          symbol:
            typeof raw.symbol === "string" ? raw.symbol : "",
          alert_type: normalizedType,
          severity,
          message:
            typeof raw.message === "string"
              ? raw.message
              : "Alert triggered.",
          payload:
            raw.payload && typeof raw.payload === "object"
              ? (raw.payload as Record<string, unknown>)
              : {},
          triggered_at:
            typeof raw.triggered_at === "string"
              ? raw.triggered_at
              : "",
        };
      })
    );
  },
};

// ─── Research ───────────────────────────────────────

export const researchApi = {
  generateReport(symbol: string): Promise<ResearchReport> {
    return fetchApi(`/research/factor-exposure?symbol=${encodeURIComponent(symbol)}`);
  },

  getRegime(): Promise<RegimeData> {
    return fetchApi(`/regime/current`);
  },

  getCorrelationGraph(): Promise<{
    nodes: CorrelationNode[];
    edges: CorrelationEdge[];
  }> {
    return fetchApi("/research/correlation-graph");
  },
};

export interface KillSwitchStatus {
  active: boolean;
  env_override: boolean;
  reason: string | null;
  triggered_by: string | null;
  triggered_at: string | null;
}

export interface AuditLogEntry {
  id: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  actor_user_id: string | null;
  status: string | null;
  timestamp: string | null;
  metadata: Record<string, unknown>;
}

export const tradingApi = {
  getMode(): Promise<{ mode: string; is_live: boolean; kill_switch_active: boolean }> {
    return fetchApi("/trading/mode");
  },

  getKillSwitch(): Promise<KillSwitchStatus> {
    return fetchApi("/trading/kill-switch");
  },

  triggerKillSwitch(reason?: string): Promise<KillSwitchStatus> {
    return fetchApi("/trading/kill-switch", {
      method: "POST",
      body: JSON.stringify(reason ? { reason } : {}),
    });
  },

  resetKillSwitch(reason?: string): Promise<KillSwitchStatus> {
    return fetchApi("/trading/kill-switch/reset", {
      method: "POST",
      body: JSON.stringify(reason ? { reason } : {}),
    });
  },

  getAuditLog(
    limit = 50,
    offset = 0
  ): Promise<{ entries: AuditLogEntry[]; total: number; limit: number; offset: number }> {
    return fetchApi(`/trading/audit-log?limit=${limit}&offset=${offset}`);
  },

  getUpstoxLoginUrl(): Promise<{ login_url: string }> {
    return fetchApi("/auth/upstox/login-url");
  },

  getUpstoxAuthStatus(): Promise<{ authenticated: boolean; profile: unknown; connection_status: string }> {
    return fetchApi("/auth/upstox/status");
  },
};

export const systemApi = {
  getLiveDataHealth(): Promise<Record<string, "up" | "down">> {
    return fetchApi<Record<string, "up" | "down">>("/health/live-data");
  },
};

export const paperTradingApi = {
  submitOrder(order: {
    symbol: string;
    side: "BUY" | "SELL";
    quantity: number;
    order_type: "MARKET" | "LIMIT";
    limit_price?: number;
    signal_relation?: "AGREEMENT" | "AGAINST" | "INDEPENDENT" | "AUTO";
  }): Promise<unknown> {
    return fetchApi("/paper-trade/order", {
      method: "POST",
      body: JSON.stringify(order),
    });
  },
  getPositions(): Promise<unknown[]> {
    return fetchApi<unknown[]>("/paper-trade/positions");
  },
  getHistory(): Promise<unknown[]> {
    return fetchApi<unknown[]>("/paper-trade/history");
  },
  getPnl(): Promise<unknown> {
    return fetchApi<unknown>("/paper-trade/pnl");
  },
  resetWallet(): Promise<unknown> {
    return fetchApi<unknown>("/paper-trade/reset", { method: "POST" });
  },
  cancelOrder(orderId: string, symbol: string): Promise<unknown> {
    return fetchApi<unknown>(`/paper-trade/cancel/${encodeURIComponent(orderId)}?symbol=${encodeURIComponent(symbol)}`, { method: "POST" });
  },
};

export const signalsApi = {
  getSignal(symbol: string): Promise<SignalResponse> {
    return fetchApi(`/signals/${encodeURIComponent(symbol)}`);
  },
};

export const watchlistApi = {
  getWatchlist(list_id: number = 0): Promise<{ symbols: string[] }> {
    return fetchApi<{ symbols: string[] }>(`/watchlist?list_id=${list_id}`);
  },
  addSymbol(symbol: string, list_id: number = 0): Promise<{ symbols: string[] }> {
    return fetchApi<{ symbols: string[] }>("/watchlist", {
      method: "POST",
      body: JSON.stringify({ symbol, list_id }),
    });
  },
  removeSymbol(symbol: string, list_id: number = 0): Promise<{ symbols: string[] }> {
    return fetchApi<{ symbols: string[] }>(`/watchlist/${encodeURIComponent(symbol)}?list_id=${list_id}`, {
      method: "DELETE",
    });
  },
};

export const onboardingApi = {
  completeOnboarding(data: { profile: any; organization: any; marketPrefs: any; workspace: any }): Promise<any> {
    return fetchApi("/onboarding", {
      method: "POST",
      body: JSON.stringify(data),
    });
  }
};
