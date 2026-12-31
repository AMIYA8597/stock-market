"""Centralized Role-Based Access Control (RBAC) policy and FastAPI guards.

This module is the single source of truth for:
- Organization roles (tenant-scoped) and platform roles (global, never derived
  from ``OrgMember.role`` because every new user owns a personal org).
- Fine-grained ``resource:action`` permissions.
- Explicit least-privilege ``ROLE_PERMISSIONS`` matrix (no implicit numeric
  hierarchy leaks such as ``BILLING_ADMIN`` inheriting ``ADMIN`` rights).
- API-key scope enforcement when ``auth_method == "API_KEY"``.
- Role-transition rules preventing privilege escalation or ownership theft.
- Reusable FastAPI dependency factories (``require_permission``,
  ``require_any_permission``, ``enforce_permission``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException, status

if TYPE_CHECKING:
    from app.core.security import RequestContext

logger = logging.getLogger(__name__)


class OrgRole(StrEnum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    BILLING_ADMIN = "BILLING_ADMIN"
    RESEARCHER = "RESEARCHER"
    ANALYST = "ANALYST"
    TRADER = "TRADER"
    VIEWER = "VIEWER"
    API_USER = "API_USER"


class PlatformRole(StrEnum):
    SUPERADMIN = "SUPERADMIN"


class Permission(StrEnum):
    # Organization identity & administration (tenant-scoped)
    ORG_MEMBERS_READ = "org:members:read"
    ORG_MEMBERS_INVITE = "org:members:invite"
    ORG_ROLES_MANAGE = "org:roles:manage"
    ORG_API_KEYS_READ = "org:api_keys:read"
    ORG_API_KEYS_WRITE = "org:api_keys:write"
    ORG_AUDIT_READ = "org:audit:read"

    # Billing (tenant-scoped)
    BILLING_SUBSCRIPTION_VIEW = "billing:subscription:view"
    BILLING_READ = "billing:read"
    BILLING_MANAGE = "billing:manage"

    # Alerts (tenant-scoped)
    ALERTS_READ = "alerts:read"
    ALERTS_WRITE = "alerts:write"

    # Trading & safety controls (tenant-scoped)
    TRADING_READ = "trading:read"
    TRADING_KILL_SWITCH = "trading:kill_switch"

    # Platform-wide / cross-tenant controls (SUPERADMIN only)
    PLATFORM_CONTENT_MANAGE = "platform:content:manage"
    PLATFORM_NOTIFICATIONS_SEND = "platform:notifications:send"
    PLATFORM_MODELS_TRAIN = "platform:models:train"
    PLATFORM_INSTRUMENTS_SYNC = "platform:instruments:sync"
    PLATFORM_INGEST_TRIGGER = "platform:ingest:trigger"
    PLATFORM_AUDIT_READ = "platform:audit:read"
    PLATFORM_BROKER_MANAGE = "platform:broker:manage"


PLATFORM_PERMISSIONS: frozenset[Permission] = frozenset(
    p for p in Permission if p.value.startswith("platform:")
)

_VIEWER_PERMS: frozenset[Permission] = frozenset(
    {
        Permission.BILLING_SUBSCRIPTION_VIEW,
        Permission.ALERTS_READ,
        Permission.TRADING_READ,
    }
)

_CONTRIBUTOR_PERMS: frozenset[Permission] = _VIEWER_PERMS | frozenset(
    {
        Permission.ALERTS_WRITE,
    }
)

_ORG_ADMIN_PERMS: frozenset[Permission] = _CONTRIBUTOR_PERMS | frozenset(
    {
        Permission.ORG_MEMBERS_READ,
        Permission.ORG_MEMBERS_INVITE,
        Permission.ORG_ROLES_MANAGE,
        Permission.ORG_API_KEYS_READ,
        Permission.ORG_API_KEYS_WRITE,
        Permission.ORG_AUDIT_READ,
        Permission.BILLING_READ,
        Permission.BILLING_MANAGE,
        Permission.TRADING_KILL_SWITCH,
    }
)

ROLE_PERMISSIONS: dict[OrgRole, frozenset[Permission]] = {
    OrgRole.OWNER: _ORG_ADMIN_PERMS,
    OrgRole.ADMIN: _ORG_ADMIN_PERMS,
    # BILLING_ADMIN is strictly scoped to billing — it cannot read/invite members,
    # manage roles, create/list API keys, read audit logs, or alter alerts/trading.
    OrgRole.BILLING_ADMIN: _VIEWER_PERMS
    | frozenset({Permission.BILLING_READ, Permission.BILLING_MANAGE}),
    OrgRole.RESEARCHER: _CONTRIBUTOR_PERMS,
    OrgRole.ANALYST: _CONTRIBUTOR_PERMS,
    OrgRole.TRADER: _CONTRIBUTOR_PERMS,
    OrgRole.VIEWER: _VIEWER_PERMS,
    OrgRole.API_USER: frozenset({Permission.ALERTS_READ, Permission.TRADING_READ}),
}

ROLE_HIERARCHY: dict[str, int] = {
    OrgRole.OWNER.value: 5,
    OrgRole.ADMIN.value: 4,
    OrgRole.BILLING_ADMIN.value: 0,  # isolated scope; use BILLING_* permissions explicitly
    OrgRole.RESEARCHER.value: 3,
    OrgRole.ANALYST.value: 2,
    OrgRole.TRADER.value: 2,
    OrgRole.VIEWER.value: 1,
    OrgRole.API_USER.value: 1,
}


def normalize_org_role(role: str | None) -> OrgRole | None:
    """Parse a role string into ``OrgRole``, returning ``None`` if unknown."""
    if not role or not isinstance(role, str):
        return None
    normalized = role.strip().upper()
    try:
        return OrgRole(normalized)
    except ValueError:
        return None


def normalize_platform_role(role: str | None) -> PlatformRole | None:
    """Parse a platform role string into ``PlatformRole``, returning ``None`` if unknown."""
    if not role or not isinstance(role, str):
        return None
    normalized = role.strip().upper()
    try:
        return PlatformRole(normalized)
    except ValueError:
        return None


def has_permission(ctx: RequestContext, permission: Permission) -> bool:
    """Return True iff ``ctx`` holds the exact requested least-privilege permission."""
    # Platform permissions NEVER come from organization roles or API keys.
    if permission in PLATFORM_PERMISSIONS:
        return (
            getattr(ctx, "auth_method", None) != "API_KEY"
            and normalize_platform_role(ctx.platform_role) == PlatformRole.SUPERADMIN
        )

    # API-key callers are restricted strictly to the scopes stored on the key.
    if getattr(ctx, "auth_method", None) == "API_KEY":
        scopes: frozenset[str] = getattr(ctx, "scopes", frozenset()) or frozenset()
        return permission.value in scopes

    org_role = normalize_org_role(ctx.organization_role)
    if org_role is None:
        return False
    return permission in ROLE_PERMISSIONS.get(org_role, frozenset())


def enforce_permission(
    ctx: RequestContext,
    permission: Permission,
    *,
    require_org: bool = False,
) -> RequestContext:
    """Assert ``ctx`` has ``permission`` (and optionally an org context) or raise 403."""
    if require_org and not ctx.organization_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization context required",
        )
    if not has_permission(ctx, permission):
        logger.warning(
            "rbac_denied permission=%s user_id=%s org_id=%s org_role=%s platform_role=%s auth_method=%s",
            permission.value,
            ctx.user_id,
            ctx.organization_id,
            ctx.organization_role,
            ctx.platform_role,
            ctx.auth_method,
        )
        detail = (
            "Platform administrator access is required for this operation."
            if permission in PLATFORM_PERMISSIONS
            else f"Insufficient permissions: requires '{permission.value}'."
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    return ctx


def require_permission(
    permission: Permission,
    *,
    require_org: bool = False,
) -> Callable[..., object]:
    """FastAPI dependency factory enforcing a single RBAC permission."""
    from app.core.security import get_current_context

    async def _checker(ctx: RequestContext = Depends(get_current_context)) -> RequestContext:
        return enforce_permission(ctx, permission, require_org=require_org)

    return _checker


def require_any_permission(
    *permissions: Permission,
    require_org: bool = False,
) -> Callable[..., object]:
    """FastAPI dependency factory enforcing at least one of the listed permissions."""
    from app.core.security import get_current_context

    if not permissions:
        raise ValueError("require_any_permission requires at least one permission")

    async def _checker(ctx: RequestContext = Depends(get_current_context)) -> RequestContext:
        if require_org and not ctx.organization_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Organization context required",
            )
        if not any(has_permission(ctx, perm) for perm in permissions):
            logger.warning(
                "rbac_denied permissions=%s user_id=%s org_id=%s org_role=%s platform_role=%s",
                [p.value for p in permissions],
                ctx.user_id,
                ctx.organization_id,
                ctx.organization_role,
                ctx.platform_role,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this operation.",
            )
        return ctx

    return _checker


def can_manage_role_transition(
    actor_role: str | None,
    target_current_role: str | None,
    target_new_role: str | None,
) -> tuple[bool, str]:
    """Validate an organization role change or invitation role grant.

    Rules:
    - Actor must be ``OWNER`` or ``ADMIN``.
    - ``target_new_role`` must be a valid ``OrgRole``.
    - Only ``OWNER`` can grant ``OWNER`` or modify an existing ``OWNER``.
    """
    actor = normalize_org_role(actor_role)
    if actor not in (OrgRole.OWNER, OrgRole.ADMIN):
        return False, "Organization admin access is required."

    new_role = normalize_org_role(target_new_role)
    if new_role is None:
        return False, f"Invalid role. Must be one of {sorted(r.value for r in OrgRole)}."

    current = normalize_org_role(target_current_role) if target_current_role else None
    if actor != OrgRole.OWNER and (new_role == OrgRole.OWNER or current == OrgRole.OWNER):
        return False, "Only the organization owner can change ownership."

    return True, ""
