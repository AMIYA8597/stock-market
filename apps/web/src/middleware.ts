import { NextResponse, type NextRequest } from 'next/server';
import { createServerClient } from '@supabase/ssr';
import type { User } from '@supabase/supabase-js';
import createMiddleware from 'next-intl/middleware';
import { routing } from './i18n/routing';
import {
  NQ_SESSION_ACCESS_COOKIE,
  NQ_SESSION_REFRESH_COOKIE,
  getLocalSession,
  verifySupabaseJwt,
} from './lib/auth-session';
import {
  DEFAULT_REDIRECT_COOKIE_MAX_AGE_SECONDS,
  buildServerCookieOptions,
  buildSupabaseCookieOptions,
  deleteCookieWithAttrs,
} from './lib/cookies';

const intlMiddleware = createMiddleware(routing);

// Match ONLY genuine static asset extensions so market symbol routes containing
// dots (e.g. /markets/stocks/RELIANCE.NS, /markets/stocks/BRK.B, /markets/crypto/BTC.USD)
// never bypass authentication middleware.
const STATIC_ASSET_RE =
  /\.(?:png|jpg|jpeg|gif|webp|avif|svg|ico|css|js|mjs|map|woff2?|ttf|eot|otf|txt|xml|webmanifest)$/i;

const NEXT_COOKIE = 'nq_next';
const NEXT_PARAM = 'nq_next';

// Edge-safe structured JSON logger (avoids bundling UI deps into Edge middleware).
function logMiddlewareWarn(message: string, requestId: string, err?: unknown): void {
  const entry: Record<string, unknown> = {
    timestamp: new Date().toISOString(),
    level: 'warn',
    service: 'neuroquant-web-edge',
    logger: 'middleware',
    message,
    request_id: requestId,
    correlation_id: requestId,
  };
  if (err !== undefined) {
    entry.error = err instanceof Error ? err.message.slice(0, 200) : 'refresh_failed';
  }
  globalThis.console?.warn(JSON.stringify(entry));
}

const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
const supabaseAnonKey =
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;

const isSupabaseConfigured = Boolean(supabaseUrl && supabaseAnonKey);
let warnedMissingSupabaseConfig = false;

export function sanitizeNextPath(raw: string | null | undefined): string {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) {
    return '/dashboard';
  }
  if (/[\u0000-\u001f\u007f]/.test(raw)) {
    return '/dashboard';
  }
  if (raw.includes('..') || raw.includes('://')) {
    return '/dashboard';
  }
  return raw;
}

export async function middleware(request: NextRequest) {
  const pathname = request.nextUrl.pathname;

  if (
    pathname.startsWith('/api') ||
    pathname.startsWith('/_next') ||
    STATIC_ASSET_RE.test(pathname)
  ) {
    return NextResponse.next();
  }

  // Run next-intl middleware to handle locales
  const response = intlMiddleware(request);

  const hasLocale = pathname.match(/^\/(en|hi|bn)(\/|$)/);
  const locale = hasLocale ? hasLocale[1] : 'en';
  const pathWithoutLocale = hasLocale ? pathname.replace(/^\/(en|hi|bn)/, '') || '/' : pathname;

  // Purely public marketing paths return immediately without any auth overhead
  const isMarketingPath =
    ['/', '/pricing', '/blog'].includes(pathWithoutLocale) || pathWithoutLocale.startsWith('/blog/');
  if (isMarketingPath) {
    return response;
  }

  const isAuthEntryPath = ['/login', '/register', '/forgot-password', '/reset-password'].includes(
    pathWithoutLocale,
  );
  const rawNextTarget = `${pathWithoutLocale}${request.nextUrl.search || ''}`;

  if (!isSupabaseConfigured) {
    if (!warnedMissingSupabaseConfig) {
      warnedMissingSupabaseConfig = true;
      logMiddlewareWarn(
        'NEXT_PUBLIC_SUPABASE_URL / NEXT_PUBLIC_SUPABASE_ANON_KEY are not set. Auth is disabled; protected routes redirect to /login.',
        request.headers.get('x-request-id') || 'edge_init',
      );
    }
    if (!isAuthEntryPath) {
      const safeNext = sanitizeNextPath(rawNextTarget);
      const url = request.nextUrl.clone();
      url.pathname = `/${locale}/login`;
      url.search = `?${NEXT_PARAM}=${encodeURIComponent(safeNext)}`;
      const redirect = NextResponse.redirect(url);
      redirect.cookies.set(
        NEXT_COOKIE,
        safeNext,
        buildServerCookieOptions({ maxAge: DEFAULT_REDIRECT_COOKIE_MAX_AGE_SECONDS }, request),
      );
      return redirect;
    }
    return response;
  }

  // Extract cookie candidate — NEVER trust unsigned claims inside it.
  const localSession = getLocalSession(request);
  let hasValidSession = false;
  let hadInvalidOrExpiredCookie = false;

  if (localSession?.access_token) {
    // 1. Fast path: cryptographically verify the JWT signature locally (HS256/RS256/ES256).
    const verified = await verifySupabaseJwt(localSession.access_token);
    if (verified) {
      hasValidSession = true;
    } else {
      // 2. Server-side verification (handles token refresh & key rotation) with 1500ms timeout.
      hadInvalidOrExpiredCookie = true;
      try {
        const supabase = createServerClient(supabaseUrl!, supabaseAnonKey!, {
          cookies: {
            getAll() {
              return request.cookies.getAll();
            },
            setAll(cookiesToSet) {
              cookiesToSet.forEach(({ name, value }) => request.cookies.set(name, value));
              cookiesToSet.forEach(({ name, value, options }) =>
                response.cookies.set(
                  name,
                  value,
                  buildSupabaseCookieOptions(options, request, { httpOnly: false }),
                ),
              );
            },
          },
        });

        const timeoutPromise = new Promise<{ data: { user: User | null }; error: Error }>((resolve) =>
          setTimeout(
            () => resolve({ data: { user: null }, error: new Error('Auth verification timeout') }),
            1500,
          ),
        );

        const result = await Promise.race([supabase.auth.getUser(), timeoutPromise]);
        if (result.data?.user && !result.error) {
          hasValidSession = true;
          hadInvalidOrExpiredCookie = false;
        }
      } catch (err) {
        logMiddlewareWarn(
          'Supabase session verification failed or timed out',
          request.headers.get('x-request-id') || 'edge_refresh',
          err,
        );
      }
    }
  }

  // Handle protected routes
  if (!hasValidSession && !isAuthEntryPath) {
    const safeNext = sanitizeNextPath(rawNextTarget);
    const url = request.nextUrl.clone();
    url.pathname = `/${locale}/login`;
    url.search = `?${NEXT_PARAM}=${encodeURIComponent(safeNext)}`;
    const redirect = NextResponse.redirect(url);
    redirect.cookies.set(
      NEXT_COOKIE,
      safeNext,
      buildServerCookieOptions({ maxAge: DEFAULT_REDIRECT_COOKIE_MAX_AGE_SECONDS }, request),
    );
    if (hadInvalidOrExpiredCookie) {
      deleteCookieWithAttrs(redirect, NQ_SESSION_ACCESS_COOKIE, request, { httpOnly: true });
      deleteCookieWithAttrs(redirect, NQ_SESSION_REFRESH_COOKIE, request, { httpOnly: true });
      const allCookies = request.cookies.getAll();
      allCookies
        .filter((c) => c.name.startsWith('sb-') && c.name.includes('-auth-token'))
        .forEach((c) => {
          deleteCookieWithAttrs(redirect, c.name, request, { httpOnly: false });
        });
    }
    return redirect;
  }

  if (hasValidSession && ['/login', '/register', '/forgot-password'].includes(pathWithoutLocale)) {
    const nextFromCookie = request.cookies.get(NEXT_COOKIE)?.value;
    const nextFromQuery = request.nextUrl.searchParams.get(NEXT_PARAM);
    const destination = sanitizeNextPath(nextFromCookie || nextFromQuery);
    const url = request.nextUrl.clone();
    const [destPath, destQuery] = destination.split('?');
    url.pathname = `/${locale}${destPath || '/dashboard'}`;
    url.search = destQuery ? `?${destQuery}` : '';
    if (url.origin !== request.nextUrl.origin) {
      url.pathname = `/${locale}/dashboard`;
      url.search = '';
    }
    const redirect = NextResponse.redirect(url);
    deleteCookieWithAttrs(redirect, NEXT_COOKIE, request, { httpOnly: true });
    return redirect;
  }

  return response;
}

export const config = {
  matcher: [
    '/((?!api|_next/static|_next/image|favicon.ico|.*\\.(?:png|jpg|jpeg|gif|webp|avif|svg|ico|css|js|mjs|map|woff2?|ttf|eot|otf|txt|xml|webmanifest)$).*)',
  ],
};
