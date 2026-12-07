/**
 * Pricing page states: an empty plan list must be labelled, never a blank page.
 */
import { test, expect } from '@playwright/test';

test('pricing shows an honest empty state when no plans exist', async ({ page }) => {
  await page.route(/\/api\/v1\/payments\/plans/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [] }) }),
  );
  await page.goto('/en/pricing');
  await expect(page.getByTestId('pricing-empty')).toBeVisible();
  await expect(page.getByText('Paid plans are not available yet')).toBeVisible();
});

test('pricing lists plans when the API returns them', async ({ page }) => {
  await page.route(/\/api\/v1\/payments\/plans/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        items: [{ id: 'pro', name: 'Pro', description: 'For traders', price_inr: 499, features: ['Signals'] }],
      }),
    }),
  );
  await page.goto('/en/pricing');
  await expect(page.getByRole('button', { name: 'Choose Pro' })).toBeVisible();
  await expect(page.getByTestId('pricing-empty')).toHaveCount(0);
});
