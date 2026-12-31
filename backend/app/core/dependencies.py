import logging
import uuid

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import RequestContext, get_current_context
from app.database.connection import get_db
from app.models.identity import User

logger = logging.getLogger(__name__)


def _as_user_id(raw: str) -> uuid.UUID | str:
    """RequestContext.user_id is always a plain str (set via str(user.id)).
    Comparing that directly against User.id - a UUID(as_uuid=True) column -
    works against real Postgres (which casts implicitly) but raises
    AttributeError: 'str' object has no attribute 'hex' when the same query
    runs against SQLite's stricter bind-parameter processing, since nothing
    ever exercised an authenticated request end-to-end against SQLite before
    now. Casting back to a real UUID keeps the query portable across both.
    """
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError):
        return raw


async def get_current_user(
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Return the User model for the authenticated context.
    Raises if user doesn't exist (e.g. if auth was API_KEY not tied to user).
    """
    if not ctx.user_id:
        raise HTTPException(status_code=401, detail="User context required")
    if getattr(ctx, "user", None) is not None:
        return ctx.user  # type: ignore[return-value]
    result = await db.execute(select(User).where(User.id == _as_user_id(ctx.user_id)))
    user = result.scalars().first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return user


async def get_current_user_or_none(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    try:
        from app.core.config import get_settings
        from app.core.security import api_key_header, oauth2_scheme

        token = await oauth2_scheme(request)
        api_key = await api_key_header(request)
        if not token and not api_key:
            cookie_token = request.cookies.get(get_settings().ACCESS_TOKEN_COOKIE_NAME)
            if not cookie_token:
                return None
        ctx = await get_current_context(request, token, api_key, db)
        if getattr(ctx, "user", None) is not None:
            return ctx.user
        if ctx.user_id:
            result = await db.execute(select(User).where(User.id == _as_user_id(ctx.user_id)))
            return result.scalars().first()
        return None
    except HTTPException:
        return None


from app.core.rbac import (
    ROLE_HIERARCHY,
    Permission,
    enforce_permission,
    normalize_org_role,
    require_any_permission,
    require_permission,
)

__all__ = [
    "Permission",
    "enforce_permission",
    "get_current_user",
    "get_current_user_or_none",
    "get_pagination",
    "get_rate_limiter",
    "get_redis",
    "require_any_permission",
    "require_billing_role",
    "require_permission",
    "require_platform_admin",
    "require_role",
]


def require_role(required_role: str):
    """Dependency factory for organization role-based access control.

    Delegates to the centralized ``ROLE_HIERARCHY`` in ``app.core.rbac`` so
    isolated roles such as ``BILLING_ADMIN`` cannot escalate to ``ADMIN``.
    Prefer ``require_permission(Permission.*)`` for new endpoints.
    """

    async def role_checker(ctx: RequestContext = Depends(get_current_context)) -> RequestContext:
        org_role = normalize_org_role(ctx.organization_role)
        user_level = ROLE_HIERARCHY.get(org_role.value, 0) if org_role else 0
        req_role = normalize_org_role(required_role)
        required_level = ROLE_HIERARCHY.get(req_role.value, 99) if req_role else 99

        if user_level < required_level:
            logger.warning(
                "insufficient_permissions org_id=%s user_id=%s role=%s required=%s",
                ctx.organization_id,
                ctx.user_id,
                ctx.organization_role,
                required_role,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires {required_role} role or higher in the organization",
            )
        return ctx

    return role_checker


DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


class PaginationParams:
    def __init__(self, skip: int = 0, limit: int = DEFAULT_PAGE_SIZE):
        self.skip = max(0, skip)
        self.offset = self.skip
        self.limit = min(max(1, limit), MAX_PAGE_SIZE)


async def get_pagination(
    skip: int = 0,
    limit: int = DEFAULT_PAGE_SIZE,
) -> PaginationParams:
    return PaginationParams(skip=skip, limit=limit)


def require_billing_role(ctx: RequestContext) -> RequestContext:
    """Allow only organization roles authorized to manage subscriptions/payments."""
    return enforce_permission(ctx, Permission.BILLING_MANAGE, require_org=True)


def require_platform_admin(ctx: RequestContext) -> RequestContext:
    """Fail-closed check for global, non-tenant-scoped administrative operations.

    Never accepts OrgMember.role ('OWNER'/'ADMIN'), since every registered user
    automatically owns a personal organization.
    """
    return enforce_permission(ctx, Permission.PLATFORM_AUDIT_READ)


def get_rate_limiter(requests: int, window: int):
    async def _rate_limiter(request: Request):
        from app.core.rate_limit import check_rate_limit, get_client_ip

        client_ip = get_client_ip(request)
        route = request.scope.get("route")
        route_path = getattr(route, "path", None) or request.url.path
        key = f"route:{route_path}:{client_ip}"
        await check_rate_limit(key, requests, window)

    return _rate_limiter


async def get_redis():
    from app.database.redis_client import get_redis_client

    return await get_redis_client()
