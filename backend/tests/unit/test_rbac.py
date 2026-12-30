"""Unit tests for centralized RBAC policy, least-privilege matrix, API-key scopes,
role-transition rules, and route-level guard enforcement.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.core.rbac import (
    PLATFORM_PERMISSIONS,
    ROLE_PERMISSIONS,
    OrgRole,
    Permission,
    PlatformRole,
    can_manage_role_transition,
    enforce_permission,
    has_permission,
    normalize_org_role,
    normalize_platform_role,
    require_any_permission,
    require_permission,
)
from app.core.security import RequestContext


def _ctx(
    org_role: str | None = None,
    platform_role: str | None = None,
    org_id: str | None = "org-1",
    auth_method: str = "SUPABASE_JWT",
    scopes: frozenset[str] | None = None,
) -> RequestContext:
    return RequestContext(
        user_id=str(uuid.uuid4()),
        organization_id=org_id,
        organization_role=org_role,
        platform_role=platform_role,
        auth_method=auth_method,
        scopes=scopes,
    )


def test_role_normalization_is_case_insensitive_and_fail_closed():
    assert normalize_org_role("owner") == OrgRole.OWNER
    assert normalize_org_role(" Billing_Admin ") == OrgRole.BILLING_ADMIN
    assert normalize_org_role("SUPERADMIN") is None
    assert normalize_org_role("unknown") is None
    assert normalize_org_role(None) is None
    assert normalize_platform_role("superadmin") == PlatformRole.SUPERADMIN
    assert normalize_platform_role("OWNER") is None
    assert normalize_platform_role("") is None


def test_no_org_role_grants_any_platform_permission():
    for role in OrgRole:
        ctx = _ctx(org_role=role.value, platform_role=None)
        for perm in PLATFORM_PERMISSIONS:
            assert has_permission(ctx, perm) is False, f"{role} must not hold {perm}"


def test_superadmin_holds_platform_permissions_but_not_via_api_key():
    sa = _ctx(org_role=None, platform_role="SUPERADMIN")
    for perm in PLATFORM_PERMISSIONS:
        assert has_permission(sa, perm) is True

    api_key_sa = _ctx(
        org_role="OWNER",
        platform_role="SUPERADMIN",
        auth_method="API_KEY",
        scopes=frozenset({p.value for p in PLATFORM_PERMISSIONS}),
    )
    for perm in PLATFORM_PERMISSIONS:
        assert has_permission(api_key_sa, perm) is False


def test_billing_admin_is_strictly_isolated():
    ctx = _ctx(org_role="BILLING_ADMIN")
    assert has_permission(ctx, Permission.BILLING_READ) is True
    assert has_permission(ctx, Permission.BILLING_MANAGE) is True
    assert has_permission(ctx, Permission.BILLING_SUBSCRIPTION_VIEW) is True

    for forbidden in (
        Permission.ORG_MEMBERS_READ,
        Permission.ORG_MEMBERS_INVITE,
        Permission.ORG_ROLES_MANAGE,
        Permission.ORG_API_KEYS_READ,
        Permission.ORG_API_KEYS_WRITE,
        Permission.ORG_AUDIT_READ,
        Permission.ALERTS_WRITE,
        Permission.TRADING_KILL_SWITCH,
    ):
        assert has_permission(ctx, forbidden) is False


def test_viewer_and_api_user_are_read_only():
    for role in ("VIEWER", "API_USER"):
        ctx = _ctx(org_role=role)
        assert has_permission(ctx, Permission.ALERTS_READ) is True
        assert has_permission(ctx, Permission.TRADING_READ) is True
        for forbidden in (
            Permission.ALERTS_WRITE,
            Permission.ORG_MEMBERS_READ,
            Permission.ORG_MEMBERS_INVITE,
            Permission.ORG_ROLES_MANAGE,
            Permission.ORG_API_KEYS_READ,
            Permission.ORG_API_KEYS_WRITE,
            Permission.ORG_AUDIT_READ,
            Permission.BILLING_READ,
            Permission.BILLING_MANAGE,
            Permission.TRADING_KILL_SWITCH,
        ):
            assert has_permission(ctx, forbidden) is False


def test_contributor_roles_can_write_alerts_but_not_admin_or_billing():
    for role in ("RESEARCHER", "ANALYST", "TRADER"):
        ctx = _ctx(org_role=role)
        assert has_permission(ctx, Permission.ALERTS_READ) is True
        assert has_permission(ctx, Permission.ALERTS_WRITE) is True
        assert has_permission(ctx, Permission.ORG_MEMBERS_INVITE) is False
        assert has_permission(ctx, Permission.ORG_AUDIT_READ) is False
        assert has_permission(ctx, Permission.BILLING_MANAGE) is False
        assert has_permission(ctx, Permission.TRADING_KILL_SWITCH) is False


def test_api_key_auth_enforces_explicit_scopes_only():
    key_ctx = _ctx(
        org_role="OWNER",  # even if set, API_KEY auth must ignore org role
        auth_method="API_KEY",
        scopes=frozenset({"alerts:read"}),
    )
    assert has_permission(key_ctx, Permission.ALERTS_READ) is True
    assert has_permission(key_ctx, Permission.ALERTS_WRITE) is False
    assert has_permission(key_ctx, Permission.ORG_API_KEYS_WRITE) is False
    assert has_permission(key_ctx, Permission.BILLING_MANAGE) is False


def test_enforce_permission_requires_org_when_requested():
    ctx = _ctx(org_role="OWNER", org_id=None)
    with pytest.raises(HTTPException) as exc:
        enforce_permission(ctx, Permission.ALERTS_WRITE, require_org=True)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_require_permission_and_require_any_permission_dependencies():
    dep = require_permission(Permission.ORG_AUDIT_READ, require_org=True)
    with pytest.raises(HTTPException) as exc:
        await dep(_ctx(org_role="VIEWER"))
    assert exc.value.status_code == 403
    ok_ctx = _ctx(org_role="ADMIN")
    assert await dep(ok_ctx) is ok_ctx

    any_dep = require_any_permission(Permission.BILLING_MANAGE, Permission.TRADING_KILL_SWITCH)
    assert await any_dep(_ctx(org_role="BILLING_ADMIN"))
    with pytest.raises(HTTPException) as exc:
        await any_dep(_ctx(org_role="VIEWER"))
    assert exc.value.status_code == 403


def test_role_transition_rules_prevent_privilege_escalation():
    assert can_manage_role_transition("VIEWER", "VIEWER", "ADMIN")[0] is False
    assert can_manage_role_transition("BILLING_ADMIN", "VIEWER", "ADMIN")[0] is False
    assert can_manage_role_transition("ADMIN", "VIEWER", "OWNER")[0] is False
    assert can_manage_role_transition("ADMIN", "OWNER", "VIEWER")[0] is False
    assert can_manage_role_transition("ADMIN", None, "OWNER")[0] is False
    assert can_manage_role_transition("ADMIN", "VIEWER", "SUPERADMIN")[0] is False
    assert can_manage_role_transition("ADMIN", "VIEWER", "TRADER") == (True, "")
    assert can_manage_role_transition("OWNER", "ADMIN", "OWNER") == (True, "")
    assert can_manage_role_transition("OWNER", "OWNER", "ADMIN") == (True, "")


def test_all_org_roles_present_in_matrix_without_platform_permissions():
    assert set(ROLE_PERMISSIONS.keys()) == set(OrgRole)
    for role, perms in ROLE_PERMISSIONS.items():
        assert perms.isdisjoint(PLATFORM_PERMISSIONS), f"{role} matrix leaked platform permission"


@pytest.mark.asyncio
async def test_upstox_login_url_requires_platform_broker_manage():
    from app.api.v1 import auth

    org_owner = _ctx(org_role="OWNER", platform_role=None)
    with pytest.raises(HTTPException) as exc:
        await auth.upstox_login_url(ctx=org_owner)
    assert exc.value.status_code == 403
