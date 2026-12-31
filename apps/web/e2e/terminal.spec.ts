import { test, expect } from '@playwright/test';
import { injectSession, mockSupabaseUser, fakeAccessToken } from './helpers/session';

test('authenticated terminal UI renders watchlist and real signal data', async ({ page, context }) => {
  await mockSupabaseUser(page, { email: 'terminal-main@example.com' });
  await page.route(/\/api\/v1\//, (route) => {
    const url = route.request().url();
    if (/\/users\/profile/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'u-term-0', email: 'terminal-main@example.com', full_name: 'Terminal Trader', role: 'user' }),
      });
    }
    if (/\/watchlist/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ symbols: ['RELIANCE'] }),
      });
    }
    if (/\/signals\/bulk/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            symbol: 'RELIANCE',
            timestamp: new Date().toISOString(),
            is_fallback: false,
            ensemble: { signal: 'BUY', direction: 'BUY', confidence: 0.74, kelly_fraction: 0.1 },
            models: {},
            model_weights: {},
            regime: { state: 'BULL', probs: { bull: 0.7 }, transition_probs: {} },
          },
        ]),
      });
    }
    if (/\/(predictions|signals)\/RELIANCE/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          symbol: 'RELIANCE',
          timestamp: new Date().toISOString(),
          is_fallback: false,
          ensemble: { signal: 'BUY', direction: 'BUY', confidence: 0.74, kelly_fraction: 0.1 },
          models: {},
          model_weights: {},
          regime: { state: 'BULL', probs: { bull: 0.7 }, transition_probs: {} },
        }),
      });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  });
  await injectSession(context, { access_token: fakeAccessToken('terminal-main@example.com') });

  await page.goto('/en/terminal');

  await expect(page).not.toHaveURL(/\/login/);
  await expect(page.getByText('RELIANCE').first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText('Loading terminal feed...')).toHaveCount(0);
});

// Production 2026-12-07: /signals/bulk took 21-25 s and every signal came back
// as an unlabelled NEUTRAL 0%. The backend now returns labelled fallbacks
// (is_fallback + fallback_reason); the terminal must clear its loading overlay
// and say "computing" / "unavailable" instead of showing a fake signal.
test('terminal labels fallback signals and clears the loading overlay', async ({ page, context }) => {
  const fallback = (symbol: string, reason: string) => ({
    symbol,
    timestamp: new Date().toISOString(),
    is_fallback: true,
    fallback_reason: reason,
    ensemble: { signal: 'NEUTRAL', direction: 'NEUTRAL', confidence: 0.5, kelly_fraction: 0 },
    models: {},
    model_weights: {},
    regime: { state: 'SIDEWAYS', probs: {}, transition_probs: {} },
  });

  await mockSupabaseUser(page, { email: 'terminal@example.com' });
  await page.route(/\/api\/v1\//, (route) => {
    const url = route.request().url();
    if (/\/users\/profile/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'u1', email: 'terminal@example.com', full_name: 'Terminal User', role: 'user' }),
      });
    }
    if (/\/watchlist/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ symbols: ['RELIANCE', 'TCS'] }) });
    }
    if (/\/signals\/bulk/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([fallback('RELIANCE', 'unavailable'), fallback('TCS', 'computing')]),
      });
    }
    if (/\/(predictions|signals)\/RELIANCE/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(fallback('RELIANCE', 'unavailable')) });
    }
    return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
  });
  await injectSession(context, { access_token: fakeAccessToken('terminal@example.com') });

  await page.goto('/en/terminal');

  await expect(page.getByTestId('watchlist-signal-unavailable').first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText('Loading terminal feed...')).toHaveCount(0);
  await expect(page.getByText('COMPUTING')).toBeVisible();
  await expect(page.getByTestId('signal-unavailable-title')).toHaveText('Signal unavailable');
});

// A selected symbol whose signal request fails must not claim "No symbol selected".
test('terminal signal panel names the selected symbol when its signal fails', async ({ page, context }) => {
  await mockSupabaseUser(page, { email: 'terminal2@example.com' });
  await page.route(/\/api\/v1\//, (route) => {
    const url = route.request().url();
    if (/\/users\/profile/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'u2', email: 'terminal2@example.com', full_name: 'Terminal User', role: 'user' }),
      });
    }
    if (/\/watchlist/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ symbols: ['RELIANCE'] }) });
    }
    if (/\/signals\/bulk/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }
    return route.fulfill({ status: 500, contentType: 'application/json', body: '{}' });
  });
  await injectSession(context, { access_token: fakeAccessToken('terminal2@example.com') });

  await page.goto('/en/terminal');

  await expect(page.getByTestId('signal-unavailable-title')).toHaveText('Signal unavailable', { timeout: 30_000 });
  await expect(page.getByText('No signal could be loaded for RELIANCE')).toBeVisible();
});
