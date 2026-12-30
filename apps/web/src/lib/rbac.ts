/**
 * Centralized frontend RBAC helpers mirroring backend `app.core.rbac`.
 *
 * NOTE: Client-side checks are for UX gating only. Authorization is always
 * enforced server-side by the FastAPI backend.
 */

export const ORG_ROLES = [
  "OWNER",
  "ADMIN",
  "BILLING_ADMIN",
  "RESEARCHER",
  "ANALYST",
  "TRADER",
  "VIEWER",
  "API_USER",
] as const;

export type OrgRole = (typeof ORG_ROLES)[number];

export type Permission =
  | "org:members:read"
  | "org:members:invite"
  | "org:roles:manage"
  | "org:api_keys:read"
  | "org:api_keys:write"
  | "org:audit:read"
  | "billing:subscription:view"
  | "billing:read"
  | "billing:manage"
  | "alerts:read"
  | "alerts:write"
  | "trading:read"
  | "trading:kill_switch";

const VIEWER_PERMS: ReadonlySet<Permission> = new Set([
  "billing:subscription:view",
  "alerts:read",
  "trading:read",
]);

const CONTRIBUTOR_PERMS: ReadonlySet<Permission> = new Set([
  ...VIEWER_PERMS,
  "alerts:write",
]);

const ORG_ADMIN_PERMS: ReadonlySet<Permission> = new Set([
  ...CONTRIBUTOR_PERMS,
  "org:members:read",
  "org:members:invite",
  "org:roles:manage",
  "org:api_keys:read",
  "org:api_keys:write",
  "org:audit:read",
  "billing:read",
  "billing:manage",
  "trading:kill_switch",
]);

const ROLE_PERMISSIONS: Record<OrgRole, ReadonlySet<Permission>> = {
  OWNER: ORG_ADMIN_PERMS,
  ADMIN: ORG_ADMIN_PERMS,
  BILLING_ADMIN: new Set([...VIEWER_PERMS, "billing:read", "billing:manage"]),
  RESEARCHER: CONTRIBUTOR_PERMS,
  ANALYST: CONTRIBUTOR_PERMS,
  TRADER: CONTRIBUTOR_PERMS,
  VIEWER: VIEWER_PERMS,
  API_USER: new Set(["alerts:read", "trading:read"]),
};

export function normalizeRole(role: string | null | undefined): OrgRole | null {
  if (!role) return null;
  const upper = role.trim().toUpperCase();
  return (ORG_ROLES as readonly string[]).includes(upper) ? (upper as OrgRole) : null;
}

export function hasPermission(
  role: string | null | undefined,
  permission: Permission
): boolean {
  const normalized = normalizeRole(role);
  if (!normalized) return false;
  return ROLE_PERMISSIONS[normalized].has(permission);
}

export function isOrgAdmin(role: string | null | undefined): boolean {
  const normalized = normalizeRole(role);
  return normalized === "OWNER" || normalized === "ADMIN";
}

export function canManageBilling(role: string | null | undefined): boolean {
  return hasPermission(role, "billing:manage");
}

export function canWriteAlerts(role: string | null | undefined): boolean {
  return hasPermission(role, "alerts:write");
}
