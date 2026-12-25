import { request } from '@playwright/test';

// The Next.js dev server compiles each route on its first request. On a cold
// machine that compile can take longer than a test's 30s navigation budget,
// and the first test to touch a route then fails for reasons unrelated to the
// app. Requesting every route the suite uses once, before any test runs, moves
// that compile cost out of the test budget. The assertions are unchanged.
const ROUTES = [
  '/en',
  '/en/login',
  '/en/register',
  '/en/forgot-password',
  '/en/reset-password',
  '/en/onboarding',
  '/en/dashboard',
  '/en/pricing',
  '/en/terminal',
  '/dashboard',
  '/terminal',
];

export default async function globalSetup(): Promise<void> {
  const baseURL = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:3000';
  const context = await request.newContext({ baseURL, timeout: 240_000 });
  try {
    for (const route of ROUTES) {
      const response = await context.get(route);
      if (!response.ok()) {
        console.warn(`e2e warm-up: ${route} responded HTTP ${response.status()}`);
      }
    }
  } finally {
    await context.dispose();
  }
}
