import { NextResponse, type NextRequest } from 'next/server';
import { createClient } from '@supabase/supabase-js';
import {
  buildServerCookieOptions,
  deleteCookieWithAttrs,
  MAX_SUPABASE_COOKIE_MAX_AGE_SECONDS,
} from '@/lib/cookies';

const ACCESS_COOKIE = 'nq_session_access';
const REFRESH_COOKIE = 'nq_session_refresh';

function isSameOrigin(request: NextRequest): boolean {
  const origin = request.headers.get('origin');
  if (origin) {
    try {
      return new URL(origin).origin === request.nextUrl.origin;
    } catch {
      return false;
    }
  }
  const secFetchSite = request.headers.get('sec-fetch-site')?.trim().toLowerCase();
  if (secFetchSite) {
    return secFetchSite === 'same-origin' || secFetchSite === 'same-site';
  }
  return false;
}

export async function POST(request: NextRequest) {
  if (!isSameOrigin(request)) {
    return NextResponse.json({ error: 'Invalid origin' }, { status: 403 });
  }

  const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const supabaseAnonKey =
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;

  if (!supabaseUrl || !supabaseAnonKey) {
    return NextResponse.json({ error: 'Auth not configured' }, { status: 503 });
  }

  let body: { access_token?: unknown; refresh_token?: unknown };
  try {
    body = (await request.json()) as { access_token?: unknown; refresh_token?: unknown };
  } catch {
    return NextResponse.json({ error: 'Invalid JSON body' }, { status: 400 });
  }

  const accessToken = typeof body.access_token === 'string' ? body.access_token.trim() : '';
  const refreshToken = typeof body.refresh_token === 'string' ? body.refresh_token.trim() : '';
  if (!accessToken) {
    return NextResponse.json({ error: 'Missing access_token' }, { status: 400 });
  }

  // Always verify the token server-side with Supabase before persisting any cookie.
  const supabase = createClient(supabaseUrl, supabaseAnonKey, {
    auth: { persistSession: false, autoRefreshToken: false },
  });
  const { data, error } = await supabase.auth.getUser(accessToken);
  if (error || !data?.user) {
    return NextResponse.json({ error: 'Invalid session token' }, { status: 401 });
  }

  const response = NextResponse.json({ ok: true });
  response.cookies.set(
    ACCESS_COOKIE,
    accessToken,
    buildServerCookieOptions({ maxAge: 3600 }, request),
  );
  if (refreshToken) {
    response.cookies.set(
      REFRESH_COOKIE,
      refreshToken,
      buildServerCookieOptions({ maxAge: MAX_SUPABASE_COOKIE_MAX_AGE_SECONDS }, request),
    );
  }
  return response;
}

export async function DELETE(request: NextRequest) {
  if (!isSameOrigin(request)) {
    return NextResponse.json({ error: 'Invalid origin' }, { status: 403 });
  }

  const response = NextResponse.json({ ok: true });
  deleteCookieWithAttrs(response, ACCESS_COOKIE, request, { httpOnly: true });
  deleteCookieWithAttrs(response, REFRESH_COOKIE, request, { httpOnly: true });
  return response;
}
