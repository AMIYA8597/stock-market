import { test, expect } from '@playwright/test';
import { injectSession, mockSupabaseUser, fakeAccessToken } from './helpers/session';

// 2026-12-26: invitations could be created but never accepted, and the
// settings page had no way to invite or join. The created code must be shown
// once with a plain "no email was sent" notice, and the invite calls must
// name the organization they act on.
test('settings lets an org admin invite and anyone join with a code', async ({ page, context }) => {
  const email = 'owner@example.com';
  const orgId = '11111111-1111-1111-1111-111111111111';
  const code = 'abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG';
  let invitations: Array<Record<string, unknown>> = [];
  const orgHeaderSeen: string[] = [];
  let acceptedToken: string | null = null;

  await mockSupabaseUser(page, { email });
  await page.route(/\/api\/v1\//, async (route) => {
    const req = route.request();
    const url = req.url();
    const json = (status: number, body: unknown) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

    if (/\/(users\/profile|auth\/me)/.test(url)) {
      return json(200, { id: 'u1', email, full_name: 'Owner', role: 'user', is_active: true, email_verified: true });
    }
    if (/\/organizations\/invitations\/accept$/.test(url)) {
      acceptedToken = (req.postDataJSON() as { token: string }).token;
      return json(200, { success: true, organization_id: orgId, role: 'ANALYST' });
    }
    if (/\/organizations\/[^/]+\/invitations$/.test(url)) {
      orgHeaderSeen.push(req.headers()['x-organization-id'] ?? '');
      if (req.method() === 'POST') {
        const body = req.postDataJSON() as { email: string; role: string };
        invitations = [
          {
            id: 'inv1',
            email: body.email,
            role: body.role,
            status: 'pending',
            expires_at: '2027-01-02T00:00:00Z',
            created_at: '2026-12-26T00:00:00Z',
          },
        ];
        return json(200, {
          success: true,
          message: 'Invitation created. No email was sent; share this one-time code with the invitee.',
          invitation_id: 'inv1',
          email_sent: false,
          token: code,
          expires_at: '2027-01-02T00:00:00Z',
        });
      }
      return json(200, invitations);
    }
    if (/\/organizations$/.test(url)) {
      return json(200, [{ id: orgId, name: 'Acme Research', slug: 'acme', role: 'OWNER' }]);
    }
    return json(404, {});
  });
  await injectSession(context, { access_token: fakeAccessToken(email) });

  await page.goto('/en/settings');
  const card = page.getByTestId('team-invitations');
  await expect(card).toBeVisible({ timeout: 20_000 });
  await expect(card.getByText('No invitations yet.')).toBeVisible();

  await card.getByLabel('Email').fill('analyst@example.com');
  await card.getByLabel('Role').selectOption('ANALYST');
  await card.getByRole('button', { name: 'Create invite' }).click();

  await expect(card.getByText(/No email was sent/)).toBeVisible();
  await expect(card.getByTestId('invite-code-value')).toHaveText(code);
  await expect(card.getByText('analyst@example.com')).toBeVisible();
  expect(orgHeaderSeen.length).toBeGreaterThan(0);
  expect(orgHeaderSeen.every((h) => h === orgId)).toBe(true);

  await card.getByLabel('Join with an invitation code').fill(code);
  await card.getByRole('button', { name: 'Join', exact: true }).click();
  await expect(card.getByText('Joined the organization as ANALYST.')).toBeVisible();
  expect(acceptedToken).toBe(code);

  // The fake toggle is gone; the page says what really happens.
  await expect(page.getByText('In-app only · push not available yet')).toBeVisible();
  await expect(page.getByRole('button', { name: /Broker integration — not available yet/ })).toBeDisabled();
});
