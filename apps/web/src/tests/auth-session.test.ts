// @vitest-environment node
import crypto from 'node:crypto';
import { describe, test, expect } from 'vitest';
import type { NextRequest } from 'next/server';
import { getLocalSession, verifySupabaseJwt } from '../lib/auth-session';

function signHs256(payload: Record<string, unknown>, secret: string): string {
  const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
  const body = Buffer.from(JSON.stringify(payload)).toString('base64url');
  const sig = crypto
    .createHmac('sha256', secret)
    .update(`${header}.${body}`)
    .digest('base64url');
  return `${header}.${body}.${sig}`;
}

describe('auth-session tests', () => {
  test('verifySupabaseJwt accepts validly signed unexpired HS256 token', async () => {
    const secret = 'test-super-secret-signing-key-32-bytes';
    const now = Math.floor(Date.now() / 1000);
    const token = signHs256(
      {
        sub: 'user_123',
        email: 'a@example.com',
        aud: 'authenticated',
        iss: 'https://proj.supabase.co/auth/v1',
        exp: now + 3600,
      },
      secret,
    );

    const verified = await verifySupabaseJwt(token, {
      hmacSecret: secret,
      issuer: 'https://proj.supabase.co/auth/v1',
      nowSeconds: now,
    });
    expect(verified).not.toBeNull();
    expect(verified?.sub).toBe('user_123');
    expect(verified?.email).toBe('a@example.com');
  });

  test('verifySupabaseJwt rejects wrong audience or issuer claims', async () => {
    const secret = 'test-super-secret-signing-key-32-bytes';
    const now = Math.floor(Date.now() / 1000);
    const wrongAud = signHs256(
      {
        sub: 'user_123',
        aud: 'anon',
        iss: 'https://proj.supabase.co/auth/v1',
        exp: now + 3600,
      },
      secret,
    );
    expect(
      await verifySupabaseJwt(wrongAud, {
        hmacSecret: secret,
        issuer: 'https://proj.supabase.co/auth/v1',
        nowSeconds: now,
      }),
    ).toBeNull();

    const wrongIss = signHs256(
      {
        sub: 'user_123',
        aud: 'authenticated',
        iss: 'https://evil.example/auth/v1',
        exp: now + 3600,
      },
      secret,
    );
    expect(
      await verifySupabaseJwt(wrongIss, {
        hmacSecret: secret,
        issuer: 'https://proj.supabase.co/auth/v1',
        nowSeconds: now,
      }),
    ).toBeNull();
  });

  test('getLocalSession prefers hardened HttpOnly nq_session_access cookie', () => {
    const mockRequest = {
      cookies: {
        getAll: () => [
          { name: 'nq_session_access', value: 'httponly_access_jwt' },
          { name: 'nq_session_refresh', value: 'httponly_refresh_tok' },
          { name: 'sb-myproj-auth-token', value: 'should_not_win' },
        ],
        get: (name: string) => {
          if (name === 'nq_session_access') return { name, value: 'httponly_access_jwt' };
          if (name === 'nq_session_refresh') return { name, value: 'httponly_refresh_tok' };
          return undefined;
        },
      },
    };
    const session = getLocalSession(mockRequest as unknown as NextRequest);
    expect(session).toEqual({
      access_token: 'httponly_access_jwt',
      refresh_token: 'httponly_refresh_tok',
    });
  });

  test('verifySupabaseJwt rejects forged, unsigned, wrong-secret, and expired tokens', async () => {
    const secret = 'test-super-secret-signing-key-32-bytes';
    const now = Math.floor(Date.now() / 1000);

    const forged = signHs256({ sub: 'admin', exp: now + 3600 }, 'attacker-secret');
    expect(await verifySupabaseJwt(forged, { hmacSecret: secret, nowSeconds: now })).toBeNull();

    const noneHeader = Buffer.from(JSON.stringify({ alg: 'none', typ: 'JWT' })).toString('base64url');
    const body = Buffer.from(JSON.stringify({ sub: 'admin', exp: now + 3600 })).toString('base64url');
    expect(await verifySupabaseJwt(`${noneHeader}.${body}.`, { hmacSecret: secret, nowSeconds: now })).toBeNull();
    expect(await verifySupabaseJwt(`${noneHeader}.${body}.fake`, { hmacSecret: secret, nowSeconds: now })).toBeNull();

    const expired = signHs256({ sub: 'user_123', exp: now - 10 }, secret);
    expect(await verifySupabaseJwt(expired, { hmacSecret: secret, nowSeconds: now })).toBeNull();

    const noSub = signHs256({ aud: 'authenticated', exp: now + 3600 }, secret);
    expect(await verifySupabaseJwt(noSub, { hmacSecret: secret, nowSeconds: now })).toBeNull();

    expect(await verifySupabaseJwt('not-a-jwt', { hmacSecret: secret, nowSeconds: now })).toBeNull();
    expect(await verifySupabaseJwt('', { hmacSecret: secret, nowSeconds: now })).toBeNull();
  });

  test('getLocalSession returns null when no cookies are present', () => {
    const mockRequest = {
      cookies: {
        getAll: () => [],
        get: () => undefined,
      },
    };
    expect(getLocalSession(mockRequest as unknown as NextRequest)).toBeNull();
  });

  test('getLocalSession extracts cookie candidate without trusting expires_at claim', () => {
    const testToken = ['sample', Buffer.from(JSON.stringify({ exp: 1999999999 })).toString('base64url'), 'signature'].join('.');
    const sessionData = {
      access_token: testToken,
      refresh_token: 'mock_refresh',
      expires_at: 1999999999,
      user: { id: 'usr_1' },
    };
    const b64Val = 'base64-' + Buffer.from(JSON.stringify(sessionData)).toString('base64url');

    const mockRequest = {
      cookies: {
        getAll: () => [{ name: 'sb-avizvhsyqyrtyszgfjiv-auth-token', value: b64Val }],
        get: (name: string) =>
          name === 'sb-avizvhsyqyrtyszgfjiv-auth-token' ? { name, value: b64Val } : undefined,
      },
    };

    const session = getLocalSession(mockRequest as unknown as NextRequest);
    expect(session).not.toBeNull();
    expect(session?.access_token).toBe(sessionData.access_token);
    expect(session?.expires_at).toBeUndefined();
    expect(session?.user).toBeUndefined();
  });

  test('getLocalSession reassembles chunked cookies properly', () => {
    const chunkToken = ['chunk', Buffer.from(JSON.stringify({ exp: 1999999999 })).toString('base64url'), 'signature'].join('.');
    const sessionData = {
      access_token: chunkToken,
      refresh_token: 'chunked_refresh',
      expires_at: 1999999999,
    };
    const b64Val = 'base64-' + Buffer.from(JSON.stringify(sessionData)).toString('base64url');
    const chunk0 = b64Val.slice(0, 25);
    const chunk1 = b64Val.slice(25);

    const mockRequest = {
      cookies: {
        getAll: () => [
          { name: 'sb-myproj-auth-token.0', value: chunk0 },
          { name: 'sb-myproj-auth-token.1', value: chunk1 },
        ],
        get: (name: string) => {
          if (name === 'sb-myproj-auth-token.0') return { name, value: chunk0 };
          if (name === 'sb-myproj-auth-token.1') return { name, value: chunk1 };
          return undefined;
        },
      },
    };

    const session = getLocalSession(mockRequest as unknown as NextRequest);
    expect(session).not.toBeNull();
    expect(session?.access_token).toBe(sessionData.access_token);
    expect(session?.refresh_token).toBe('chunked_refresh');
  });
});
