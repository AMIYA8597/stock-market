import { test, expect } from '@playwright/test';
import { injectSession, mockSupabaseUser, fakeAccessToken } from './helpers/session';

test('authenticated dashboard renders live portfolio KPIs and regime overview', async ({ page, context }) => {
  await mockSupabaseUser(page, { email: 'dashboard@example.com' });

  await page.route(/\/api\/v1\//, (route) => {
    const url = route.request().url();
    if (/\/users\/profile/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'u-dash-1', email: 'dashboard@example.com', full_name: 'Dash User', role: 'user' }),
      });
    }
    if (/\/paper-trade\/pnl/.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          total_equity: 1250000,
          cash_balance: 750000,
          unrealized_pnl: 25000,
          realized_pnl: 15000,
          daily_realized_loss: 0,
        }),
      });
    }
    if (/\/paper-trade\/positions/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }
    if (/\/portfolios/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }
    if (/\/alerts/.test(url)) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }
    if (/\/(predictions|signals)\//.test(url)) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          symbol: 'RELIANCE',
          ensemble: { signal: 'BUY', direction: 'BUY', confidence: 0.78, kelly_fraction: 0.1 },
          regime: { state: 'BULL', probs: { bull: 0.65, bear: 0.1, sideways: 0.2, crisis: 0.05 } },
        }),
      });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  });

  await injectSession(context, { access_token: fakeAccessToken('dashboard@example.com') });
  await page.goto('/en/dashboard');

  await expect(page).not.toHaveURL(/\/login/);
  await expect(page.getByRole('heading', { name: 'Market Dashboard & Portfolio Overview' })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText('Total Equity', { exact: true })).toBeVisible();
  await expect(page.getByText('Unrealized P&L', { exact: true })).toBeVisible();
  await expect(page.getByText('Realized P&L', { exact: true })).toBeVisible();
  await expect(page.getByText('Signal Bias', { exact: true })).toBeVisible();
  await expect(page.getByText('BUY', { exact: true }).first()).toBeVisible();
  await expect(page.getByText('78% confidence')).toBeVisible();
});
