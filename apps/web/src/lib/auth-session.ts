import type { NextRequest } from 'next/server';

export interface LocalSession {
  access_token: string;
  refresh_token?: string;
  expires_at?: number;
  user?: unknown;
}

export interface VerifiedSession {
  sub: string;
  exp: number;
  email?: string;
  role?: string;
  payload: Record<string, unknown>;
}

interface JwkKey extends JsonWebKey {
  kid?: string;
  alg?: string;
}

let jwksCache: { url: string; keys: JwkKey[]; fetchedAt: number } | null = null;
const JWKS_TTL_MS = 5 * 60 * 1000;

function base64UrlToUint8Array(input: string): Uint8Array {
  const base64 = input.replace(/-/g, '+').replace(/_/g, '/');
  const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function decodeBase64UrlJson<T = Record<string, unknown>>(part: string): T | null {
  try {
    const bytes = base64UrlToUint8Array(part);
    const json = new TextDecoder().decode(bytes);
    const parsed = JSON.parse(json);
    return parsed && typeof parsed === 'object' ? (parsed as T) : null;
  } catch {
    return null;
  }
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

function getExpectedAuthCookieName(): string | null {
  const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  if (!supabaseUrl) return null;
  try {
    const hostname = new URL(supabaseUrl).hostname;
    const projectRef = hostname.split('.')[0];
    return projectRef ? `sb-${projectRef}-auth-token` : null;
  } catch {
    return null;
  }
}

export const NQ_SESSION_ACCESS_COOKIE = 'nq_session_access';
export const NQ_SESSION_REFRESH_COOKIE = 'nq_session_refresh';

/**
 * Extract the raw auth cookie candidate from the request.
 *
 * Prefers the hardened HttpOnly `nq_session_access` / `nq_session_refresh`
 * cookies set by `/api/internal/auth/session`, falling back to Supabase's
 * `sb-*-auth-token` cookie when present.
 *
 * SECURITY: This does NOT verify the JWT signature or trust any claims
 * inside the cookie. Callers MUST verify the token cryptographically via
 * `verifySupabaseJwt()` or server-side via `supabase.auth.getUser()` before
 * granting access to protected routes.
 */
export function getLocalSession(request: Pick<NextRequest, 'cookies'>): LocalSession | null {
  const nqAccess = request.cookies.get(NQ_SESSION_ACCESS_COOKIE)?.value?.trim();
  if (nqAccess) {
    const nqRefresh = request.cookies.get(NQ_SESSION_REFRESH_COOKIE)?.value?.trim();
    return {
      access_token: nqAccess,
      refresh_token: nqRefresh || undefined,
    };
  }

  const allCookies = request.cookies.getAll();
  const expectedBase = getExpectedAuthCookieName();
  const authCookie = allCookies.find((c) => {
    if (expectedBase) {
      return c.name === expectedBase || c.name.startsWith(`${expectedBase}.`);
    }
    return c.name.startsWith('sb-') && c.name.includes('-auth-token');
  });
  if (!authCookie) return null;

  const baseKey = authCookie.name.replace(/\.\d+$/, '');
  let fullValue = '';
  const singleCookie = request.cookies.get(baseKey);
  if (singleCookie?.value) {
    fullValue = singleCookie.value;
  } else {
    const chunks: string[] = [];
    for (let i = 0; ; i++) {
      const chunk = request.cookies.get(`${baseKey}.${i}`);
      if (!chunk?.value) break;
      chunks.push(chunk.value);
    }
    fullValue = chunks.join('');
  }

  if (!fullValue) return null;

  let raw = fullValue;
  if (raw.startsWith('base64-')) {
    try {
      raw = new TextDecoder().decode(base64UrlToUint8Array(raw.slice(7)));
    } catch {
      return null;
    }
  }

  try {
    const data = JSON.parse(raw);
    if (!data) return null;
    if (Array.isArray(data)) {
      if (typeof data[0] !== 'string' || !data[0]) return null;
      return {
        access_token: data[0],
        refresh_token: typeof data[1] === 'string' ? data[1] : undefined,
      };
    }
    const candidate = data as Partial<LocalSession>;
    if (typeof candidate.access_token !== 'string' || !candidate.access_token) {
      return null;
    }
    return {
      access_token: candidate.access_token,
      refresh_token: typeof candidate.refresh_token === 'string' ? candidate.refresh_token : undefined,
    };
  } catch {
    return null;
  }
}

async function fetchJwksKeys(jwksUrl: string): Promise<JwkKey[]> {
  const now = Date.now();
  if (jwksCache && jwksCache.url === jwksUrl && now - jwksCache.fetchedAt < JWKS_TTL_MS) {
    return jwksCache.keys;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 1500);
  try {
    const res = await fetch(jwksUrl, { signal: controller.signal, cache: 'no-store' });
    if (!res.ok) return [];
    const body = (await res.json()) as { keys?: JwkKey[] };
    const keys = Array.isArray(body?.keys) ? body.keys : [];
    jwksCache = { url: jwksUrl, keys, fetchedAt: now };
    return keys;
  } catch {
    return [];
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Cryptographically verify a JWT signature and standard claims (`exp`, `nbf`, `sub`, `aud`, `iss`)
 * using Web Crypto (Edge & Node compatible).
 *
 * Supports:
 * - HS256 when `options.hmacSecret` (or `process.env.SUPABASE_JWT_SECRET`) is set.
 * - RS256 / ES256 via JWKS when `options.jwksUrl` (or `NEXT_PUBLIC_SUPABASE_URL`) is set.
 *
 * Always rejects unsigned (`alg: "none"`), malformed, expired, wrong-audience,
 * wrong-issuer, or forged tokens.
 */
export async function verifySupabaseJwt(
  token: string,
  options: {
    hmacSecret?: string;
    jwksUrl?: string;
    audience?: string;
    issuer?: string;
    clockSkewSeconds?: number;
    nowSeconds?: number;
  } = {},
): Promise<VerifiedSession | null> {
  if (!token || typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  const [headerPart, payloadPart, signaturePart] = parts;
  if (!headerPart || !payloadPart || !signaturePart) return null;

  const header = decodeBase64UrlJson<{ alg?: string; kid?: string }>(headerPart);
  const payload = decodeBase64UrlJson<Record<string, unknown>>(payloadPart);
  if (!header || !payload || typeof header.alg !== 'string') return null;

  const alg = header.alg.toUpperCase();
  if (alg === 'NONE') return null;

  const now = options.nowSeconds ?? Math.floor(Date.now() / 1000);
  const skew = options.clockSkewSeconds ?? 30;
  const exp = payload.exp;
  const nbf = payload.nbf;
  const sub = payload.sub;

  if (typeof exp !== 'number' || !Number.isFinite(exp) || exp <= now + skew) {
    return null;
  }
  if (typeof nbf === 'number' && Number.isFinite(nbf) && nbf > now + skew) {
    return null;
  }
  if (typeof sub !== 'string' || !sub) {
    return null;
  }

  // Enforce `aud` claim against expected audience (default: Supabase 'authenticated').
  const expectedAud = options.audience ?? 'authenticated';
  const aud = payload.aud;
  const audMatches =
    typeof aud === 'string'
      ? aud === expectedAud
      : Array.isArray(aud) && aud.some((entry) => entry === expectedAud);
  if (!audMatches) {
    return null;
  }

  // Enforce `iss` claim against NEXT_PUBLIC_SUPABASE_URL/auth/v1 when configured.
  const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const expectedIss =
    options.issuer ??
    (supabaseUrl ? `${supabaseUrl.replace(/\/+$/, '')}/auth/v1` : undefined);
  if (expectedIss) {
    if (typeof payload.iss !== 'string' || payload.iss.replace(/\/+$/, '') !== expectedIss.replace(/\/+$/, '')) {
      return null;
    }
  }

  let signatureBytes: Uint8Array;
  try {
    signatureBytes = base64UrlToUint8Array(signaturePart);
  } catch {
    return null;
  }
  const signingInput = new TextEncoder().encode(`${headerPart}.${payloadPart}`);

  let verified = false;
  if (alg === 'HS256') {
    const secret = options.hmacSecret ?? process.env.SUPABASE_JWT_SECRET;
    if (!secret) return null;
    try {
      const key = await crypto.subtle.importKey(
        'raw',
        new TextEncoder().encode(secret),
        { name: 'HMAC', hash: 'SHA-256' },
        false,
        ['verify'],
      );
      verified = await crypto.subtle.verify(
        'HMAC',
        key,
        toArrayBuffer(signatureBytes),
        toArrayBuffer(signingInput),
      );
    } catch {
      return null;
    }
  } else if (alg === 'RS256' || alg === 'ES256') {
    const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
    const jwksUrl =
      options.jwksUrl ??
      (supabaseUrl ? `${supabaseUrl.replace(/\/+$/, '')}/auth/v1/.well-known/jwks.json` : '');
    if (!jwksUrl) return null;

    const keys = await fetchJwksKeys(jwksUrl);
    const matchingKeys = header.kid
      ? keys.filter((k) => k.kid === header.kid)
      : keys;

    for (const jwk of matchingKeys) {
      try {
        if (alg === 'RS256' && jwk.kty === 'RSA') {
          const key = await crypto.subtle.importKey(
            'jwk',
            jwk,
            { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' },
            false,
            ['verify'],
          );
          if (
            await crypto.subtle.verify(
              'RSASSA-PKCS1-v1_5',
              key,
              toArrayBuffer(signatureBytes),
              toArrayBuffer(signingInput),
            )
          ) {
            verified = true;
            break;
          }
        } else if (alg === 'ES256' && jwk.kty === 'EC') {
          const key = await crypto.subtle.importKey(
            'jwk',
            jwk,
            { name: 'ECDSA', namedCurve: 'P-256' },
            false,
            ['verify'],
          );
          if (
            await crypto.subtle.verify(
              { name: 'ECDSA', hash: 'SHA-256' },
              key,
              toArrayBuffer(signatureBytes),
              toArrayBuffer(signingInput),
            )
          ) {
            verified = true;
            break;
          }
        }
      } catch {
        continue;
      }
    }
  } else {
    return null;
  }

  if (!verified) return null;

  return {
    sub,
    exp,
    email: typeof payload.email === 'string' ? payload.email : undefined,
    role: typeof payload.role === 'string' ? payload.role : undefined,
    payload,
  };
}
