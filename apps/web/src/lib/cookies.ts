import type { CookieOptions } from '@supabase/ssr';
import type { NextRequest, NextResponse } from 'next/server';

export const DEFAULT_REDIRECT_COOKIE_MAX_AGE_SECONDS = 600; // 10 minutes
export const MAX_SUPABASE_COOKIE_MAX_AGE_SECONDS = 604800; // 7 days

type RequestLike = Pick<NextRequest, 'headers'> & {
  nextUrl?: Pick<NextRequest['nextUrl'], 'protocol'>;
};

/**
 * Return true whenever cookies must carry the `Secure` attribute.
 * Always true in production, on Vercel deployments, or when the request arrived over HTTPS.
 */
export function isSecureCookieContext(request?: RequestLike): boolean {
  if (process.env.NODE_ENV === 'production' || process.env.VERCEL === '1') {
    return true;
  }
  if (request?.nextUrl?.protocol === 'https:') {
    return true;
  }
  const forwardedProto = request?.headers
    ?.get('x-forwarded-proto')
    ?.split(',')[0]
    ?.trim()
    ?.toLowerCase();
  if (forwardedProto === 'https') {
    return true;
  }
  return false;
}

function normalizeSameSite(value: CookieOptions['sameSite']): 'lax' | 'strict' {
  if (value === 'strict') {
    return 'strict';
  }
  return 'lax';
}

function clampMaxAge(value: number | undefined, cap: number): number | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return undefined;
  }
  if (value <= 0) {
    return 0;
  }
  return Math.min(Math.floor(value), cap);
}

/**
 * Hardened defaults for server-only cookies (e.g. `nq_next`).
 * Enforces `HttpOnly`, `SameSite=Lax|Strict`, `Path=/`, and `Secure` in prod/HTTPS.
 */
export function buildServerCookieOptions(
  overrides: CookieOptions = {},
  request?: RequestLike,
): CookieOptions {
  const maxAge = clampMaxAge(overrides.maxAge, MAX_SUPABASE_COOKIE_MAX_AGE_SECONDS);
  return {
    ...overrides,
    path: overrides.path ?? '/',
    httpOnly: true,
    sameSite: normalizeSameSite(overrides.sameSite),
    secure: isSecureCookieContext(request) || Boolean(overrides.secure),
    ...(maxAge !== undefined ? { maxAge } : {}),
  };
}

/**
 * Hardened cookie options for `@supabase/ssr` session cookies.
 *
 * Note: Supabase's browser client (`createBrowserClient`) reads `sb-*-auth-token`
 * to attach `Authorization: Bearer` headers when calling the FastAPI backend, so
 * `httpOnly` defaults to `false` here until the backend migrates off bearer headers.
 * Backend-issued `nq_access_token` / `nq_refresh_token` cookies are always `HttpOnly`.
 */
export function buildSupabaseCookieOptions(
  options: CookieOptions = {},
  request?: RequestLike,
  config: { httpOnly?: boolean } = {},
): CookieOptions {
  const maxAge = clampMaxAge(options.maxAge, MAX_SUPABASE_COOKIE_MAX_AGE_SECONDS);
  return {
    ...options,
    path: options.path ?? '/',
    httpOnly: config.httpOnly ?? false,
    sameSite: normalizeSameSite(options.sameSite),
    secure: isSecureCookieContext(request) || Boolean(options.secure),
    ...(maxAge !== undefined ? { maxAge } : {}),
  };
}

/**
 * Delete a cookie using matching `path`, `sameSite`, `secure`, and `httpOnly` attributes
 * so browsers reliably remove the cookie instead of ignoring a mismatched deletion.
 */
export function deleteCookieWithAttrs(
  response: Pick<NextResponse, 'cookies'>,
  name: string,
  request?: RequestLike,
  options: { httpOnly?: boolean; path?: string; sameSite?: 'lax' | 'strict' } = {},
): void {
  response.cookies.set(name, '', {
    path: options.path ?? '/',
    maxAge: 0,
    expires: new Date(0),
    httpOnly: options.httpOnly ?? true,
    sameSite: options.sameSite ?? 'lax',
    secure: isSecureCookieContext(request),
  });
}

/**
 * Browser-safe cookie defaults for `createBrowserClient`.
 */
export function getBrowserSupabaseCookieOptions(): {
  path: string;
  sameSite: 'lax';
  secure: boolean;
} {
  const isHttps =
    typeof window !== 'undefined'
      ? window.location.protocol === 'https:'
      : process.env.NODE_ENV === 'production';
  return {
    path: '/',
    sameSite: 'lax',
    secure: isHttps,
  };
}
