"""Invitation lifecycle and alert quote-freshness regressions.

Before this:
* an invitation could be created but never accepted (no endpoint redeemed the
  code), could not be listed or revoked, and an expired pending invite
  blocked a new one forever;
* alerts were evaluated against the latest stored quote however old it was,
  so a new alert could fire on a days-old price.

Invitation tests run against a real in-memory SQLite database.
"""

from __future__ import annotations

import types
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import organizations as orgs
from app.models.identity import Invitation, Organization, OrgMember, User
from app.services.alert_rules import MAX_QUOTE_AGE, quote_is_fresh

# ─── alert freshness ─────────────────────────────────────────────────────────

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


def test_fresh_quote_is_usable():
    assert quote_is_fresh(NOW - timedelta(minutes=2), NOW - timedelta(minutes=3), now=NOW)


def test_old_quote_is_rejected():
    assert not quote_is_fresh(NOW - MAX_QUOTE_AGE - timedelta(seconds=1), None, now=NOW)


def test_recent_fetch_of_old_provider_price_is_rejected():
    # Fetched just now, but the provider says the price is from yesterday.
    assert not quote_is_fresh(NOW, NOW - timedelta(days=1), now=NOW)


def test_naive_timestamps_are_utc():
    assert quote_is_fresh((NOW - timedelta(minutes=1)).replace(tzinfo=None), None, now=NOW)


def test_future_and_missing_timestamps_are_rejected():
    assert not quote_is_fresh(NOW + timedelta(minutes=5), None, now=NOW)
    assert not quote_is_fresh(None, None, now=NOW)


@pytest.mark.asyncio
async def test_evaluator_ignores_stale_quote(monkeypatch):
    from app.workers import alert_evaluator as ev

    alert = types.SimpleNamespace(
        id=uuid.uuid4(), alert_type="PRICE_ABOVE", threshold=100, is_active=True
    )
    instrument = types.SimpleNamespace(id=uuid.uuid4(), canonical_symbol="RELIANCE")
    stale = types.SimpleNamespace(
        instrument_id=instrument.id,
        price=500,
        previous_close=490,
        observed_at=datetime.now(UTC) - timedelta(days=3),
        provider_timestamp=None,
    )

    class _Scalars:
        def __init__(self, items):
            self._items = items

        def all(self):
            return self._items

    class _Result:
        def __init__(self, rows=None, scalar=None):
            self._rows, self._scalar = rows, scalar

        def all(self):
            return self._rows

        def scalar_one_or_none(self):
            return self._scalar

        def scalars(self):
            return _Scalars([] if self._scalar is None else [self._scalar])

    class _Session:
        calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *_a, **_k):
            _Session.calls += 1
            return _Result(rows=[(alert, instrument)]) if _Session.calls == 1 else _Result(scalar=stale)

        async def commit(self):
            raise AssertionError("stale quote must not trigger an alert")

        async def rollback(self):
            pass

    triggered: list = []

    async def _record(*a, **k):
        triggered.append(a)

    monkeypatch.setattr(ev, "async_session_factory", _Session)
    monkeypatch.setattr(ev, "record_alert_trigger", _record)
    await ev.AlertEvaluator().evaluate_alerts()
    assert triggered == []
    assert alert.is_active is True


# ─── invitations ─────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [t.__table__ for t in (User, Organization, OrgMember, Invitation)]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: User.metadata.create_all(c, tables=tables))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


async def _user(s, email: str) -> User:
    u = User(id=uuid.uuid4(), email=email, email_verified=True, status="active")
    s.add(u)
    await s.flush()
    return u


async def _setup(s):
    admin = await _user(s, "admin@example.com")
    invitee = await _user(s, "Invitee@Example.com")
    org = Organization(id=uuid.uuid4(), name="Org", slug=f"org-{uuid.uuid4().hex[:8]}", status="active")
    s.add(org)
    await s.flush()
    s.add(OrgMember(organization_id=org.id, user_id=admin.id, role="OWNER", status="active"))
    await s.commit()
    return admin, invitee, org


def _ctx(user, org=None, role=None):
    return types.SimpleNamespace(
        user_id=str(user.id),
        organization_id=str(org.id) if org else None,
        organization_role=role,
    )


async def _invite(s, admin, org, email="invitee@example.com", role="ANALYST"):
    return await orgs.invite_member(
        str(org.id), orgs.InviteRequest(email=email, role=role), ctx=_ctx(admin, org, "OWNER"), db=s
    )


@pytest.mark.asyncio
async def test_invite_then_accept_creates_membership(session):
    admin, invitee, org = await _setup(session)
    created = await _invite(session, admin, org)
    assert created["email_sent"] is False and created["token"]

    res = await orgs.accept_invitation(
        orgs.AcceptInvitationRequest(token=created["token"]), ctx=_ctx(invitee), db=session
    )
    assert res == {"success": True, "organization_id": str(org.id), "role": "ANALYST"}

    m = (
        await session.execute(
            select(OrgMember).where(OrgMember.user_id == invitee.id, OrgMember.organization_id == org.id)
        )
    ).scalars().one()
    assert m.role == "ANALYST" and m.status == "active"
    inv = (await session.execute(select(Invitation))).scalars().one()
    assert inv.status == "accepted" and inv.accepted_by_id == invitee.id

    # A used code cannot be redeemed again.
    with pytest.raises(HTTPException) as e:
        await orgs.accept_invitation(
            orgs.AcceptInvitationRequest(token=created["token"]), ctx=_ctx(invitee), db=session
        )
    assert e.value.status_code == 409


@pytest.mark.asyncio
async def test_code_for_someone_else_is_not_found(session):
    admin, _invitee, org = await _setup(session)
    stranger = await _user(session, "stranger@example.com")
    await session.commit()
    created = await _invite(session, admin, org)
    with pytest.raises(HTTPException) as e:
        await orgs.accept_invitation(
            orgs.AcceptInvitationRequest(token=created["token"]), ctx=_ctx(stranger), db=session
        )
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        await orgs.accept_invitation(
            orgs.AcceptInvitationRequest(token="x" * 43), ctx=_ctx(stranger), db=session
        )
    assert e.value.status_code == 404


@pytest.mark.asyncio
async def test_expired_invite_is_rejected_and_does_not_block_a_new_one(session):
    admin, invitee, org = await _setup(session)
    created = await _invite(session, admin, org)
    inv = (await session.execute(select(Invitation))).scalars().one()
    inv.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await session.commit()

    with pytest.raises(HTTPException) as e:
        await orgs.accept_invitation(
            orgs.AcceptInvitationRequest(token=created["token"]), ctx=_ctx(invitee), db=session
        )
    assert e.value.status_code == 410

    again = await _invite(session, admin, org)
    assert again["token"] != created["token"]


@pytest.mark.asyncio
async def test_duplicate_pending_invite_and_existing_member_conflict(session):
    admin, _invitee, org = await _setup(session)
    await _invite(session, admin, org, email="INVITEE@example.com")
    with pytest.raises(HTTPException) as e:
        await _invite(session, admin, org, email="invitee@EXAMPLE.com")
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        await _invite(session, admin, org, email="admin@example.com")
    assert e.value.status_code == 409


@pytest.mark.asyncio
async def test_list_hides_codes_and_revoke_blocks_accept(session):
    admin, invitee, org = await _setup(session)
    created = await _invite(session, admin, org)

    listed = await orgs.list_invitations(str(org.id), ctx=_ctx(admin, org, "OWNER"), db=session)
    assert len(listed) == 1 and listed[0].status == "pending"
    assert created["token"] not in listed[0].model_dump_json()

    await orgs.revoke_invitation(
        str(org.id), created["invitation_id"], ctx=_ctx(admin, org, "OWNER"), db=session
    )
    with pytest.raises(HTTPException) as e:
        await orgs.accept_invitation(
            orgs.AcceptInvitationRequest(token=created["token"]), ctx=_ctx(invitee), db=session
        )
    assert e.value.status_code == 409


@pytest.mark.asyncio
async def test_other_org_cannot_list_or_revoke(session):
    admin, _invitee, org = await _setup(session)
    created = await _invite(session, admin, org)
    other = types.SimpleNamespace(
        user_id=str(admin.id), organization_id=str(uuid.uuid4()), organization_role="OWNER"
    )
    for call in (
        orgs.list_invitations(str(org.id), ctx=other, db=session),
        orgs.revoke_invitation(str(org.id), created["invitation_id"], ctx=other, db=session),
    ):
        with pytest.raises(HTTPException) as e:
            await call
        assert e.value.status_code == 403
