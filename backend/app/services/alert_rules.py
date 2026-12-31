"""Price-alert rules shared by the in-process evaluator and the Celery task.

Only the conditions below are evaluated anywhere. The API rejects any other
``alert_type`` so a user can never create an alert that silently never fires.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

SUPPORTED_ALERT_TYPES: dict[str, str] = {
    "PRICE_ABOVE": "Price at or above",
    "PRICE_BELOW": "Price at or below",
    "PERCENT_UP": "Up % from previous close",
    "PERCENT_DOWN": "Down % from previous close",
}


# A quote older than this is not evidence of the current price. Without a bound
# an alert created on a symbol whose ingestion stopped days ago would fire on
# that old price the moment it was created.
MAX_QUOTE_AGE = timedelta(minutes=15)


def _as_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def quote_is_fresh(
    observed_at: datetime | None,
    provider_timestamp: datetime | None = None,
    now: datetime | None = None,
    max_age: timedelta = MAX_QUOTE_AGE,
) -> bool:
    """True when a stored quote may be used to trigger alerts.

    ``observed_at`` is when we fetched it; ``provider_timestamp`` is when the
    provider says the price happened (a cached provider quote can be hours old
    even though we fetched it just now). The older of the two must be within
    ``max_age``. Naive timestamps (SQLite) are treated as UTC; timestamps more
    than a minute in the future are rejected as clock errors.
    """
    stamps = [_as_utc(t) for t in (observed_at, provider_timestamp) if t is not None]
    if not stamps:
        return False
    now = now or datetime.now(UTC)
    age = now - min(stamps)
    return timedelta(minutes=-1) <= age <= max_age


def alert_condition_met(
    alert_type: str,
    threshold: float | None,
    price: float,
    previous_close: float | None,
) -> bool:
    """True when ``price`` satisfies the alert. Unknown types never trigger."""
    if threshold is None:
        return False
    kind = alert_type.upper()
    if kind == "PRICE_ABOVE":
        return price >= threshold
    if kind == "PRICE_BELOW":
        return price <= threshold
    if kind in ("PERCENT_UP", "PERCENT_DOWN"):
        if not previous_close or previous_close <= 0:
            return False
        move_pct = (price - previous_close) / previous_close * 100.0
        return move_pct >= threshold if kind == "PERCENT_UP" else -move_pct >= threshold
    return False


def describe_trigger(alert_type: str, threshold: float, symbol: str, price: float) -> str:
    label = SUPPORTED_ALERT_TYPES.get(alert_type.upper(), alert_type)
    unit = "%" if alert_type.upper().startswith("PERCENT") else ""
    return f"{symbol}: {label} {threshold:g}{unit} — last price {price:,.2f}"


async def record_alert_trigger(session: Any, alert: Any, symbol: str, price: float) -> dict | None:
    """Atomically deactivate the alert and record an AlertEvent plus Notification.

    Uses a conditional ``UPDATE ... WHERE id = :id AND is_active = true`` so
    concurrent evaluators cannot fire the same alert twice. Returns ``None`` if
    another worker already triggered this alert. Caller commits.
    """
    from sqlalchemy import update

    from app.models.alerts import Alert, AlertEvent
    from app.models.notification import Notification

    now = datetime.now(UTC)
    if hasattr(session, "execute"):
        claim_stmt = (
            update(Alert)
            .where(Alert.id == alert.id, Alert.is_active.is_(True))
            .values(is_active=False, last_triggered_at=now)
            .returning(Alert.id)
        )
        claimed = (await session.execute(claim_stmt)).scalar_one_or_none()
        if claimed is None:
            return None

    message = describe_trigger(alert.alert_type, float(alert.threshold), symbol, price)
    alert.is_active = False
    alert.last_triggered_at = now
    event_data = {
        "alert_name": f"{symbol} {alert.alert_type}",
        "message": message,
        "severity": 3,
        "trigger_price": price,
        "threshold": float(alert.threshold),
    }
    session.add(
        AlertEvent(
            alert_id=alert.id,
            organization_id=alert.organization_id,
            event_data=event_data,
            is_delivered=False,
            created_at=now,
        )
    )
    session.add(
        Notification(
            user_id=alert.user_id,
            title=f"Alert triggered: {symbol}",
            message=message,
            level="warning",
            created_at=now,
        )
    )
    return event_data
