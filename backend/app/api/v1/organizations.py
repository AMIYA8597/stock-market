import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_rate_limiter
from app.core.rbac import Permission, can_manage_role_transition, require_permission
from app.core.security import (
    RequestContext,
    get_current_context,
)
from app.database.connection import get_db
from app.models.identity import ApiKey, Invitation, Organization, OrgMember, User

router = APIRouter(prefix="/organizations", tags=["organizations"])

INVITATION_TTL = timedelta(days=7)


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _as_utc(ts: datetime) -> datetime:
    # SQLite returns naive datetimes; they are stored as UTC.
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts

class OrganizationResponse(BaseModel):
    id: str
    name: str
    slug: str
    role: str

@router.get("", response_model=list[OrganizationResponse])
async def list_user_organizations(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db)
):
    # Returns organizations the user is a member of (paginated)
    user_id = uuid.UUID(ctx.user_id)
    result = await db.execute(
        select(Organization, OrgMember)
        .join(OrgMember, OrgMember.organization_id == Organization.id)
        .where(OrgMember.user_id == user_id, OrgMember.status == "active")
        .order_by(Organization.name.asc())
        .offset(offset)
        .limit(limit)
    )
    rows = result.all()
    return [
        OrganizationResponse(
            id=str(org.id),
            name=org.name,
            slug=org.slug,
            role=member.role
        )
        for org, member in rows
    ]

# Members
class MemberResponse(BaseModel):
    id: str
    user_id: str
    email: str
    full_name: str | None
    role: str
    status: str

@router.get("/{org_id}/members", response_model=list[MemberResponse])
async def list_members(
    org_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_MEMBERS_READ, require_org=True)),
    db: AsyncSession = Depends(get_db)
):
    if ctx.organization_id != org_id:
        raise HTTPException(status_code=403, detail="Cross-organization access denied")

    result = await db.execute(
        select(OrgMember, User)
        .join(User, User.id == OrgMember.user_id)
        .where(OrgMember.organization_id == uuid.UUID(org_id))
        .order_by(User.email.asc())
        .offset(offset)
        .limit(limit)
    )
    rows = result.all()
    return [
        MemberResponse(
            id=str(member.id),
            user_id=str(user.id),
            email=user.email,
            full_name=user.full_name,
            role=member.role,
            status=member.status
        )
        for member, user in rows
    ]

class InviteRequest(BaseModel):
    email: EmailStr
    role: str = "VIEWER"

@router.post("/{org_id}/invitations")
async def invite_member(
    org_id: str,
    payload: InviteRequest,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_MEMBERS_INVITE, require_org=True)),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=20, window=60)),
):
    if ctx.organization_id != org_id:
        raise HTTPException(status_code=403, detail="Cross-organization access denied")

    from app.core.idempotency import run_idempotent

    async def _op() -> dict:
        from app.api.v1.admin import VALID_ORG_ROLES

        role = payload.role.upper().strip()
        if role not in VALID_ORG_ROLES:
            raise HTTPException(
                status_code=400, detail=f"role must be one of {sorted(VALID_ORG_ROLES)}"
            )
        allowed, reason = can_manage_role_transition(ctx.organization_role, None, role)
        if not allowed:
            raise HTTPException(status_code=403, detail=reason)

        email = _normalize_email(payload.email)
        org_uuid = uuid.UUID(org_id)
        now = datetime.now(UTC)

        already_member = await db.execute(
            select(OrgMember.id)
            .join(User, User.id == OrgMember.user_id)
            .where(OrgMember.organization_id == org_uuid, func.lower(User.email) == email)
        )
        if already_member.first():
            raise HTTPException(status_code=409, detail="User is already a member")

        # A pending invitation that has expired must not block a fresh one.
        existing = await db.execute(
            select(Invitation).where(
                Invitation.organization_id == org_uuid,
                func.lower(Invitation.email) == email,
                Invitation.status == "pending",
            )
        )
        for inv in existing.scalars().all():
            if _as_utc(inv.expires_at) > now:
                raise HTTPException(status_code=409, detail="Invitation already pending")
            inv.status = "expired"

        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()

        invitation = Invitation(
            organization_id=org_uuid,
            inviter_id=uuid.UUID(ctx.user_id),
            email=email,
            role=role,
            token_hash=token_hash,
            status="pending",
            expires_at=now + INVITATION_TTL,
        )
        db.add(invitation)
        await db.commit()

        # No invitation email is sent: the platform has no outbound mail
        # configured. The inviting admin gets the code exactly once (only its
        # SHA-256 is stored) and shares it; the invitee redeems it with
        # POST /organizations/invitations/accept while signed in with this email.
        return {
            "success": True,
            "message": "Invitation created. No email was sent; share this one-time code with the invitee.",
            "invitation_id": str(invitation.id),
            "email_sent": False,
            "token": token,
            "expires_at": invitation.expires_at.isoformat(),
        }

    return await run_idempotent(
        db,
        scope=f"POST:/api/v1/organizations/{org_id}/invitations",
        actor_key=f"org:{org_id}:user:{ctx.user_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )


class InvitationResponse(BaseModel):
    id: str
    email: str
    role: str
    status: str
    expires_at: datetime
    created_at: datetime | None


def _effective_status(inv: Invitation, now: datetime) -> str:
    if inv.status == "pending" and _as_utc(inv.expires_at) <= now:
        return "expired"
    return inv.status


@router.get("/{org_id}/invitations", response_model=list[InvitationResponse])
async def list_invitations(
    org_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_MEMBERS_READ, require_org=True)),
    db: AsyncSession = Depends(get_db),
):
    """Invitations of the caller's organization. Codes are never returned again."""
    if ctx.organization_id != org_id:
        raise HTTPException(status_code=403, detail="Cross-organization access denied")
    result = await db.execute(
        select(Invitation)
        .where(Invitation.organization_id == uuid.UUID(org_id))
        .order_by(Invitation.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    now = datetime.now(UTC)
    return [
        InvitationResponse(
            id=str(inv.id),
            email=inv.email,
            role=inv.role,
            status=_effective_status(inv, now),
            expires_at=inv.expires_at,
            created_at=inv.created_at,
        )
        for inv in result.scalars().all()
    ]


@router.delete("/{org_id}/invitations/{invitation_id}")
async def revoke_invitation(
    org_id: str,
    invitation_id: str,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_MEMBERS_INVITE, require_org=True)),
    db: AsyncSession = Depends(get_db),
):
    if ctx.organization_id != org_id:
        raise HTTPException(status_code=403, detail="Cross-organization access denied")
    try:
        inv_uuid = uuid.UUID(invitation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Invitation not found") from exc
    result = await db.execute(
        select(Invitation).where(
            Invitation.id == inv_uuid, Invitation.organization_id == uuid.UUID(org_id)
        )
    )
    inv = result.scalars().first()
    if inv is None:
        raise HTTPException(status_code=404, detail="Invitation not found")
    if inv.status != "pending":
        raise HTTPException(status_code=409, detail=f"Invitation is already {inv.status}")
    inv.status = "revoked"
    await db.commit()
    return {"success": True, "status": "revoked"}


class AcceptInvitationRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)


@router.post("/invitations/accept")
async def accept_invitation(
    payload: AcceptInvitationRequest,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(get_rate_limiter(requests=15, window=60)),
):
    """Redeem an invitation code. The signed-in user's email must match the invite."""
    if not ctx.user_id:
        raise HTTPException(status_code=401, detail="Sign in to accept an invitation")
    user = await db.get(User, uuid.UUID(ctx.user_id))
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to accept an invitation")

    token_hash = hashlib.sha256(payload.token.strip().encode()).hexdigest()
    result = await db.execute(
        select(Invitation).where(Invitation.token_hash == token_hash).with_for_update()
    )
    inv = result.scalars().first()
    # Same answer for unknown codes and other people's codes so codes cannot be probed.
    if inv is None or _normalize_email(inv.email) != _normalize_email(user.email):
        raise HTTPException(status_code=404, detail="Invitation not found")

    now = datetime.now(UTC)
    if inv.status != "pending":
        raise HTTPException(status_code=409, detail=f"Invitation is already {inv.status}")
    if _as_utc(inv.expires_at) <= now:
        inv.status = "expired"
        await db.commit()
        raise HTTPException(status_code=410, detail="Invitation has expired")

    existing = await db.execute(
        select(OrgMember).where(
            OrgMember.organization_id == inv.organization_id, OrgMember.user_id == user.id
        )
    )
    if existing.scalars().first() is not None:
        raise HTTPException(status_code=409, detail="You are already a member of this organization")

    db.add(
        OrgMember(
            organization_id=inv.organization_id,
            user_id=user.id,
            role=inv.role.upper(),
            status="active",
        )
    )
    inv.status = "accepted"
    inv.accepted_by_id = user.id
    inv.accepted_at = now
    await db.commit()
    from app.core.security import invalidate_auth_context_cache_distributed

    await invalidate_auth_context_cache_distributed(str(user.auth_id))
    return {
        "success": True,
        "organization_id": str(inv.organization_id),
        "role": inv.role.upper(),
    }

# API Keys
ALLOWED_API_KEY_SCOPES: frozenset[str] = frozenset({
    "market:read",
    "signals:read",
    "predictions:read",
    "portfolio:read",
    "portfolio:write",
    "paper:read",
    "paper:write",
    "alerts:read",
    "alerts:write",
    "backtests:read",
    "backtests:write",
    "research:read",
    "watchlists:read",
    "watchlists:write",
    "org:read",
})


def _validate_api_key_scopes(raw_scopes: str) -> str:
    tokens = [
        tok.strip().lower()
        for part in raw_scopes.split(",")
        for tok in part.split()
        if tok.strip()
    ]
    if not tokens:
        raise HTTPException(status_code=400, detail="At least one valid API key scope is required.")
    invalid = sorted({t for t in tokens if t not in ALLOWED_API_KEY_SCOPES})
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported API key scope(s): {', '.join(invalid)}.",
        )
    return ",".join(dict.fromkeys(tokens))


class ApiKeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    scopes: str = Field(..., min_length=1, max_length=500)

@router.post("/{org_id}/api-keys")
async def create_api_key(
    org_id: str,
    payload: ApiKeyCreate,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_API_KEYS_WRITE, require_org=True)),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=10, window=60)),
):
    if ctx.organization_id != org_id:
        raise HTTPException(status_code=403, detail="Cross-organization access denied")

    normalized_scopes = _validate_api_key_scopes(payload.scopes)

    from app.core.idempotency import run_idempotent

    async def _op() -> dict:
        raw_key = secrets.token_urlsafe(32)
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        prefix = raw_key[:8]

        api_key = ApiKey(
            organization_id=uuid.UUID(org_id),
            created_by_id=uuid.UUID(ctx.user_id),
            prefix=prefix,
            key_hash=key_hash,
            name=payload.name,
            scopes=normalized_scopes,
            status="active",
        )
        db.add(api_key)
        await db.commit()

        return {
            "success": True,
            "data": {
                "id": str(api_key.id),
                "key": raw_key,  # Show only once!
                "prefix": prefix,
                "scopes": api_key.scopes,
            },
        }

    return await run_idempotent(
        db,
        scope=f"POST:/api/v1/organizations/{org_id}/api-keys",
        actor_key=f"org:{org_id}:user:{ctx.user_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )

@router.get("/{org_id}/api-keys")
async def list_api_keys(
    org_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_API_KEYS_READ, require_org=True)),
    db: AsyncSession = Depends(get_db)
):
    if ctx.organization_id != org_id:
        raise HTTPException(status_code=403, detail="Cross-organization access denied")

    result = await db.execute(
        select(ApiKey)
        .where(ApiKey.organization_id == uuid.UUID(org_id), ApiKey.status == "active")
        .order_by(ApiKey.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    keys = result.scalars().all()

    return {
        "success": True,
        "data": [
            {
                "id": str(k.id),
                "name": k.name,
                "prefix": k.prefix,
                "scopes": k.scopes,
                "created_at": k.created_at.isoformat()
            } for k in keys
        ]
    }

class OrganizationCreate(BaseModel):
    name: str
    slug: str

@router.post("", response_model=OrganizationResponse)
async def create_organization(
    payload: OrganizationCreate,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    from app.core.idempotency import run_idempotent

    async def _op() -> OrganizationResponse:
        user_id = uuid.UUID(ctx.user_id)
        org = Organization(name=payload.name, slug=payload.slug)
        db.add(org)
        await db.flush()
        member = OrgMember(organization_id=org.id, user_id=user_id, role="OWNER", status="active")
        db.add(member)
        await db.commit()
        from app.core.security import invalidate_auth_context_cache_distributed

        user_auth_id = getattr(getattr(ctx, "user", None), "auth_id", None)
        await invalidate_auth_context_cache_distributed(
            str(user_auth_id) if user_auth_id else str(ctx.user_id)
        )
        return OrganizationResponse(id=str(org.id), name=org.name, slug=org.slug, role="OWNER")

    return await run_idempotent(
        db,
        scope="POST:/api/v1/organizations",
        actor_key=f"user:{ctx.user_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )
