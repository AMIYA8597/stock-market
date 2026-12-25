"""Regression tests for paper-order cancellation (audit fix).

Before the fix, cancelling a limit BUY never released the cash it had reserved,
cancelling could flip a FILLED order to CANCELLED, and the owner check was
optional. These tests pin the corrected behaviour with a fake session.
"""

from __future__ import annotations

import asyncio
import types
import uuid
from decimal import Decimal

import pytest
from sqlalchemy.dialects import postgresql

from app.services.paper_trading import cancel_pending_order


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _Session:
    """Returns queued results in order and records every statement it was given."""

    def __init__(self, *results):
        self._results = list(results)
        self.statements = []
        self.committed = 0

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return self._results.pop(0)

    async def commit(self):
        self.committed += 1

    async def refresh(self, obj):
        return None


def _order(side: str, qty: str, limit: str, owner: uuid.UUID | None = None):
    return types.SimpleNamespace(
        id=uuid.uuid4(),
        user_id=owner or uuid.uuid4(),
        side=side,
        quantity=Decimal(qty),
        limit_price=Decimal(limit),
        order_type="LIMIT",
        status="PENDING",
    )


def test_cancelling_a_limit_buy_releases_exactly_the_reserved_cash():
    owner = uuid.uuid4()
    order = _order("BUY", "2", "50")  # place_order reserved 2 * 50 = 100
    wallet = types.SimpleNamespace(locked_margin=Decimal("150"), user_id=owner)
    db = _Session(_Result(order), _Result(wallet))

    result = asyncio.run(cancel_pending_order(db, str(order.id), str(owner)))

    assert result.status == "CANCELLED"
    assert wallet.locked_margin == Decimal("50")
    assert db.committed == 1


def test_cancelling_a_sell_leaves_wallet_margin_alone():
    owner = uuid.uuid4()
    order = _order("SELL", "3", "40")
    # Only the order lookup is queued: a SELL reserves no cash, so no wallet read happens.
    db = _Session(_Result(order))

    asyncio.run(cancel_pending_order(db, str(order.id), str(owner)))

    assert order.status == "CANCELLED"
    assert len(db.statements) == 1


def test_only_pending_orders_are_selectable():
    """A filled order must not be cancellable: the lookup itself filters on PENDING."""
    owner = uuid.uuid4()
    db = _Session(_Result(None))

    with pytest.raises(ValueError):
        asyncio.run(cancel_pending_order(db, str(uuid.uuid4()), str(owner)))

    sql = str(db.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "'PENDING'" in sql


def test_another_users_order_is_not_found():
    owner = uuid.uuid4()
    other = uuid.uuid4()
    db = _Session(_Result(None))  # the owner filter in the query matches nothing

    with pytest.raises(ValueError):
        asyncio.run(cancel_pending_order(db, str(uuid.uuid4()), str(other)))

    sql = str(db.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert str(other).replace("-", "") in sql.replace("-", "")
    assert str(owner).replace("-", "") not in sql.replace("-", "")


def test_malformed_order_id_is_a_clean_value_error():
    db = _Session()
    with pytest.raises(ValueError, match="permission"):
        asyncio.run(cancel_pending_order(db, "not-a-uuid", str(uuid.uuid4())))
    assert db.statements == []
