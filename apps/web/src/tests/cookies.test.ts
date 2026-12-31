// @vitest-environment node
import { describe, expect, test, vi, afterEach } from 'vitest';
import {
  buildServerCookieOptions,
  buildSupabaseCookieOptions,
  deleteCookieWithAttrs,
  isSecureCookieContext,
} from '../lib/cookies';

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('cookie hardening helpers', () => {
  test('isSecureCookieContext enforces Secure in production and on HTTPS', () => {
    vi.stubEnv('NODE_ENV', 'production');
    expect(isSecureCookieContext()).toBe(true);

    vi.stubEnv('NODE_ENV', 'development');
    vi.stubEnv('VERCEL', '0');
    expect(
      isSecureCookieContext({
        headers: new Headers({ 'x-forwarded-proto': 'https, http' }),
        nextUrl: { protocol: 'http:' },
      }),
    ).toBe(true);
    expect(
      isSecureCookieContext({
        headers: new Headers(),
        nextUrl: { protocol: 'http:' },
      }),
    ).toBe(false);
  });

  test('buildServerCookieOptions forces HttpOnly, SameSite=lax|strict, Path=/, and caps maxAge', () => {
    vi.stubEnv('NODE_ENV', 'production');
    const opts = buildServerCookieOptions({
      httpOnly: false,
      sameSite: 'none' as unknown as 'lax',
      maxAge: 9999999,
      secure: false,
    });
    expect(opts.httpOnly).toBe(true);
    expect(opts.sameSite).toBe('lax');
    expect(opts.secure).toBe(true);
    expect(opts.path).toBe('/');
    expect(opts.maxAge).toBe(604800);

    const strict = buildServerCookieOptions({ sameSite: 'strict', maxAge: 600 });
    expect(strict.sameSite).toBe('strict');
    expect(strict.maxAge).toBe(600);
  });

  test('buildSupabaseCookieOptions enforces HttpOnly by default, Secure, SameSite, Path=/, and maxAge cap', () => {
    vi.stubEnv('NODE_ENV', 'production');
    const opts = buildSupabaseCookieOptions({
      sameSite: 'none' as unknown as 'lax',
      maxAge: 34560000,
    });
    expect(opts.httpOnly).toBe(true);
    expect(opts.sameSite).toBe('lax');
    expect(opts.secure).toBe(true);
    expect(opts.path).toBe('/');
    expect(opts.maxAge).toBe(604800);
  });

  test('deleteCookieWithAttrs sets matching attributes and expires immediately', () => {
    vi.stubEnv('NODE_ENV', 'production');
    const set = vi.fn();
    deleteCookieWithAttrs({ cookies: { set } } as never, 'nq_next', undefined, {
      httpOnly: true,
    });
    expect(set).toHaveBeenCalledWith(
      'nq_next',
      '',
      expect.objectContaining({
        path: '/',
        maxAge: 0,
        httpOnly: true,
        sameSite: 'lax',
        secure: true,
      }),
    );
  });
});
