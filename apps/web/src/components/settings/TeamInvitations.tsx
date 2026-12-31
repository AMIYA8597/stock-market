"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Card, CardContent, CardHeader, CardTitle, CardDescription, Button, ListEmptyState,
  optimisticUpdateById, runOptimistic,
} from "@neuroquant/ui";
import { Copy, Users } from "lucide-react";
import {
  ApiError,
  INVITABLE_ROLES,
  organizationsApi,
  type CreatedInvitation,
  type OrgInvitation,
  type OrganizationSummary,
} from "@/lib/api-client";

const ADMIN_ROLES = new Set(["OWNER", "ADMIN"]);

const fieldClass =
  "w-full rounded-md border border-[var(--border-subtle)] bg-transparent px-3 py-2 text-sm text-[var(--nq-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--nq-accent)]";

function errorText(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  return err instanceof Error ? err.message : "Request failed";
}

export function TeamInvitations() {
  const [orgs, setOrgs] = useState<OrganizationSummary[] | null>(null);
  const [orgsError, setOrgsError] = useState<string | null>(null);
  const [orgId, setOrgId] = useState<string>("");

  const [invitations, setInvitations] = useState<OrgInvitation[]>([]);
  const [listError, setListError] = useState<string | null>(null);

  const [email, setEmail] = useState("");
  const [role, setRole] = useState<string>("VIEWER");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreatedInvitation | null>(null);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const [code, setCode] = useState("");
  const [accepting, setAccepting] = useState(false);
  const [acceptMsg, setAcceptMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const adminOrgs = (orgs ?? []).filter((o) => ADMIN_ROLES.has(o.role.toUpperCase()));

  const loadOrgs = useCallback(async () => {
    try {
      const list = await organizationsApi.list();
      setOrgs(list);
      setOrgsError(null);
      const firstAdmin = list.find((o) => ADMIN_ROLES.has(o.role.toUpperCase()));
      setOrgId((current) => current || firstAdmin?.id || "");
    } catch (err) {
      setOrgs([]);
      setOrgsError(errorText(err));
    }
  }, []);

  const loadInvitations = useCallback(async (id: string) => {
    if (!id) return;
    try {
      setInvitations(await organizationsApi.listInvitations(id));
      setListError(null);
    } catch (err) {
      setInvitations([]);
      setListError(errorText(err));
    }
  }, []);

  useEffect(() => {
    void loadOrgs();
  }, [loadOrgs]);

  useEffect(() => {
    void loadInvitations(orgId);
  }, [orgId, loadInvitations]);

  async function onInvite(e: React.FormEvent) {
    e.preventDefault();
    if (!orgId || !email.trim()) return;
    setCreating(true);
    setInviteError(null);
    setCreated(null);
    setCopied(false);
    try {
      const res = await organizationsApi.invite(orgId, email.trim(), role);
      setCreated(res);
      setEmail("");
      await loadInvitations(orgId);
    } catch (err) {
      setInviteError(errorText(err));
    } finally {
      setCreating(false);
    }
  }

  async function onRevoke(id: string) {
    const previousStatus = invitations.find((inv) => inv.id === id)?.status ?? "pending";
    setListError(null);
    await runOptimistic({
      snapshot: () => previousStatus,
      apply: () =>
        setInvitations((prev) => optimisticUpdateById(prev, id, { status: "revoked" })),
      commit: () => organizationsApi.revokeInvitation(orgId, id),
      rollback: (prevStatus) =>
        setInvitations((prev) => optimisticUpdateById(prev, id, { status: prevStatus })),
      onSuccess: () => {
        void loadInvitations(orgId);
      },
      onError: (err) => {
        setListError(errorText(err));
      },
    });
  }

  async function onAccept(e: React.FormEvent) {
    e.preventDefault();
    if (!code.trim()) return;
    setAccepting(true);
    setAcceptMsg(null);
    try {
      const res = await organizationsApi.acceptInvitation(code.trim());
      setAcceptMsg({ ok: true, text: `Joined the organization as ${res.role}.` });
      setCode("");
      await loadOrgs();
    } catch (err) {
      setAcceptMsg({ ok: false, text: errorText(err) });
    } finally {
      setAccepting(false);
    }
  }

  async function copyCode() {
    if (!created) return;
    try {
      await navigator.clipboard.writeText(created.token);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <Card className="bg-[var(--bg-surface)] border-[var(--border-subtle)]" data-testid="team-invitations">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          <Users className="h-5 w-5" /> Team &amp; Invitations
        </CardTitle>
        <CardDescription>
          Invite people to an organization you administer, or join one with an invitation code.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        <form onSubmit={onAccept} className="space-y-2">
          <label htmlFor="invite-code" className="text-sm font-medium text-[var(--nq-text-primary)]">
            Join with an invitation code
          </label>
          <div className="flex gap-2">
            <input
              id="invite-code"
              className={fieldClass}
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="Paste the code you were given"
              autoComplete="off"
            />
            <Button type="submit" disabled={accepting || code.trim().length < 16}>
              {accepting ? "Joining…" : "Join"}
            </Button>
          </div>
          <p className="text-xs text-[var(--nq-text-secondary)]">
            The code only works for the email address it was issued to.
          </p>
          {acceptMsg && (
            <p
              role="status"
              className={`text-sm ${acceptMsg.ok ? "text-[var(--nq-bull)]" : "text-[var(--nq-bear)]"}`}
            >
              {acceptMsg.text}
            </p>
          )}
        </form>

        {orgsError && <p className="text-sm text-[var(--nq-bear)]">Could not load organizations: {orgsError}</p>}

        {orgs !== null && adminOrgs.length === 0 && !orgsError && (
          <p className="text-sm text-[var(--nq-text-secondary)]">
            You are not an owner or admin of any organization, so you cannot invite members.
          </p>
        )}

        {adminOrgs.length > 0 && (
          <div className="space-y-4 border-t border-[var(--border-subtle)] pt-4">
            <form onSubmit={onInvite} className="grid gap-2 sm:grid-cols-[1fr_2fr_1fr_auto] sm:items-end">
              <div>
                <label htmlFor="invite-org" className="text-xs text-[var(--nq-text-secondary)]">Organization</label>
                <select id="invite-org" className={fieldClass} value={orgId} onChange={(e) => setOrgId(e.target.value)}>
                  {adminOrgs.map((o) => (
                    <option key={o.id} value={o.id}>{o.name}</option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="invite-email" className="text-xs text-[var(--nq-text-secondary)]">Email</label>
                <input
                  id="invite-email"
                  type="email"
                  required
                  className={fieldClass}
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="colleague@example.com"
                />
              </div>
              <div>
                <label htmlFor="invite-role" className="text-xs text-[var(--nq-text-secondary)]">Role</label>
                <select id="invite-role" className={fieldClass} value={role} onChange={(e) => setRole(e.target.value)}>
                  {INVITABLE_ROLES.map((r) => (
                    <option key={r} value={r}>{r}</option>
                  ))}
                </select>
              </div>
              <Button type="submit" disabled={creating || !email.trim()}>
                {creating ? "Creating…" : "Create invite"}
              </Button>
            </form>
            {inviteError && <p className="text-sm text-[var(--nq-bear)]">{inviteError}</p>}

            {created && (
              <div className="rounded-md border border-[var(--nq-accent)] bg-white/5 p-3 text-sm" role="status">
                <p className="font-medium text-[var(--nq-text-primary)]">
                  No email was sent. Share this one-time code with the invitee — it will not be shown again.
                </p>
                <div className="mt-2 flex items-center gap-2">
                  <code className="break-all rounded bg-black/30 px-2 py-1 text-xs" data-testid="invite-code-value">
                    {created.token}
                  </code>
                  <Button type="button" variant="outline" onClick={copyCode}>
                    <Copy className="mr-1 h-4 w-4" /> {copied ? "Copied" : "Copy"}
                  </Button>
                </div>
                <p className="mt-1 text-xs text-[var(--nq-text-secondary)]">
                  Expires {new Date(created.expires_at).toLocaleString()}.
                </p>
              </div>
            )}

            {listError && <p className="text-sm text-[var(--nq-bear)]">{listError}</p>}
            {invitations.length === 0 && !listError ? (
              <ListEmptyState
                title="No invitations yet."
                description="Invite a teammate using the form above to generate a one-time invitation code."
              />
            ) : (
              <ul className="divide-y divide-[var(--border-subtle)]">
                {invitations.map((inv) => (
                  <li key={inv.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
                    <span className="text-[var(--nq-text-primary)]">{inv.email}</span>
                    <span className="text-xs text-[var(--nq-text-secondary)]">
                      {inv.role} · {inv.status}
                      {inv.status === "pending" && ` · expires ${new Date(inv.expires_at).toLocaleDateString()}`}
                    </span>
                    {inv.status === "pending" && (
                      <Button type="button" variant="outline" onClick={() => onRevoke(inv.id)}>
                        Revoke
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
