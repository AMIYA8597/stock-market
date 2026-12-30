'use client';
import { useEffect, useState } from 'react';
import { useLocale } from 'next-intl';
import { createClient } from '@/lib/supabase/client';
import { authApi, ApiError } from '@/lib/api-client';
import { Link } from '@/i18n/navigation';

type Step = 'credentials' | 'unverified';

function sanitizeNextParam(raw: string | null): string | null {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) {
    return null;
  }
  if (/[\u0000-\u001f\u007f]/.test(raw) || raw.includes('..') || raw.includes('://')) {
    return null;
  }
  return raw;
}

export default function LoginPage() {
  const locale = useLocale();
  const [step, setStep] = useState<Step>('credentials');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [otp, setOtp] = useState('');
  const [nextPath, setNextPath] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [submitting, setSubmitting] = useState(false);

  // Read from window.location rather than useSearchParams() so this page
  // doesn't need a Suspense boundary to build statically.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const registeredEmail = params.get('email');
    if (params.get('registered') === '1' && registeredEmail) {
      setEmail(registeredEmail);
      setInfo('Account created. Please sign in.');
    }
    const safeNext = sanitizeNextParam(params.get('nq_next'));
    if (safeNext) {
      setNextPath(safeNext);
    }
  }, []);

  const establishSessionAndRedirect = async (accessToken: string, refreshToken: string | null) => {
    const supabase = createClient();
    await supabase.auth.setSession({ access_token: accessToken, refresh_token: refreshToken ?? '' });
    // Mirror session tokens into hardened HttpOnly cookies via server route handler.
    const sessionController = new AbortController();
    const sessionTimer = setTimeout(() => sessionController.abort(), 5000);
    try {
      await fetch('/api/internal/auth/session', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ access_token: accessToken, refresh_token: refreshToken ?? '' }),
        signal: sessionController.signal,
      });
    } catch {
      // Non-fatal: middleware also verifies Supabase session cookie server-side.
    } finally {
      clearTimeout(sessionTimer);
    }
    const query = nextPath ? `?nq_next=${encodeURIComponent(nextPath)}` : '';
    window.location.href = `/${locale}/login${query}`;
  };

  const handlePasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setInfo('');
    if (!email.trim() || !password) {
      setError('Please enter your email and password.');
      return;
    }
    setSubmitting(true);
    try {
      const tokens = await authApi.login({ email: email.trim(), password });
      await establishSessionAndRedirect(tokens.access_token, tokens.refresh_token);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) {
        setStep('unverified');
        setError('Please verify your email before signing in.');
      } else if (err instanceof ApiError && err.status === 429) {
        setError(err.message);
      } else if (err instanceof ApiError && err.status === 401) {
        // Unified error message prevents account enumeration.
        setError('Invalid email or password.');
      } else {
        setError(err instanceof ApiError ? err.message : 'Something went wrong. Please try again.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleResendOtp = async () => {
    setError('');
    setInfo('');
    setSubmitting(true);
    try {
      await authApi.resendOtp({ email: email.trim(), purpose: 'signup' });
      setInfo('If the account is pending verification, a new code has been sent.');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not send a new code. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleVerifySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      const tokens = await authApi.verifySignupOtp({ email: email.trim(), otp: otp.trim(), password });
      await establishSessionAndRedirect(tokens.access_token, tokens.refresh_token);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Verification failed. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col items-center justify-center p-24">
      {step === 'credentials' && (
        <form onSubmit={handlePasswordSubmit} className="flex flex-col gap-4 w-80">
          <h1 className="text-2xl font-bold">Sign In</h1>
          {info && <p className="text-green-500 text-sm">{info}</p>}
          {error && <p className="text-red-500 text-sm">{error}</p>}
          <input
            type="email"
            placeholder="Email"
            autoComplete="email"
            autoFocus
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="border border-[var(--nq-border)] bg-[var(--nq-bg-surface)] p-2 text-[var(--nq-text-primary)] placeholder:text-[var(--nq-text-secondary)]"
          />
          <input
            type="password"
            placeholder="Password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="border border-[var(--nq-border)] bg-[var(--nq-bg-surface)] p-2 text-[var(--nq-text-primary)] placeholder:text-[var(--nq-text-secondary)]"
          />
          <button type="submit" disabled={submitting} className="bg-blue-600 text-white p-2 disabled:opacity-50">
            {submitting ? 'Signing in...' : 'Sign In'}
          </button>
          <div className="flex justify-between text-sm">
            <Link href="/register" className="text-blue-500">Create account</Link>
            <Link href="/forgot-password" className="text-blue-500">Forgot Password?</Link>
          </div>
        </form>
      )}

      {step === 'unverified' && (
        <form onSubmit={handleVerifySubmit} className="flex flex-col gap-4 w-80">
          <h1 className="text-2xl font-bold">Verify Your Email</h1>
          <p className="text-sm text-[var(--nq-text-secondary)]">
            Enter the verification code sent to {email}, or request a new one.
          </p>
          {error && <p className="text-red-500 text-sm">{error}</p>}
          {info && <p className="text-green-500 text-sm">{info}</p>}
          <input
            type="text"
            inputMode="numeric"
            placeholder="6-digit code"
            autoFocus
            value={otp}
            onChange={(e) => setOtp(e.target.value)}
            className="border border-[var(--nq-border)] bg-[var(--nq-bg-surface)] p-2 text-[var(--nq-text-primary)] placeholder:text-[var(--nq-text-secondary)]"
          />
          <button type="submit" disabled={submitting} className="bg-blue-600 text-white p-2 disabled:opacity-50">
            {submitting ? 'Verifying...' : 'Verify & Sign In'}
          </button>
          <button type="button" onClick={handleResendOtp} disabled={submitting} className="text-sm text-blue-500 disabled:opacity-50">
            Resend code
          </button>
        </form>
      )}
    </div>
  );
}
