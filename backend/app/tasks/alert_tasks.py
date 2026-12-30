"""Canonical market alert evaluator & Celery task.

Uses keyset pagination (``Alert.id > last_id``) with ``FOR UPDATE SKIP LOCKED``
so rows are never skipped or revisited when earlier rows are deactivated.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from celery import shared_task
from sqlalchemy import desc, func, select

from app.core.cache import invalidate_alerts
from app.core.websocket_manager import ws_manager
from app.database.connection import async_session_factory
from app.models.alerts import Alert
from app.models.market import Instrument, QuoteSnapshot
from app.services.alert_rules import (
    alert_condition_met,
    quote_is_fresh,
    record_alert_trigger,
)

logger = logging.getLogger(__name__)


async def _evaluate_alerts(batch_size: int = 500, *, broadcast: bool = True) -> dict[str, int]:
    """Evaluate active alerts in keyset-paginated batches against fresh quotes."""
    last_id: Any = None
    total_checked = 0
    total_triggered = 0

    while True:
        async with async_session_factory() as session:
            stmt = (
                select(Alert, Instrument)
                .outerjoin(Instrument, Instrument.canonical_symbol == Alert.symbol)
                .where(Alert.is_active.is_(True))
            )
            if last_id is not None:
                stmt = stmt.where(Alert.id > last_id)
            stmt = (
                stmt.order_by(Alert.id)
                .limit(batch_size)
                .with_for_update(of=Alert, skip_locked=True)
            )
            result = await session.execute(stmt)
            rows = result.all()

            if not rows:
                break

            last_id = rows[-1][0].id
            total_checked += len(rows)

            # Batch-fetch the latest QuoteSnapshot per distinct instrument in one
            # portable window query instead of querying once per alert (N+1).
            inst_ids = list({inst.id for _, inst in rows if inst is not None})
            latest_quotes: dict[object, QuoteSnapshot] = {}
            if inst_ids:
                ranked = (
                    select(
                        QuoteSnapshot,
                        func.row_number()
                        .over(
                            partition_by=QuoteSnapshot.instrument_id,
                            order_by=desc(QuoteSnapshot.observed_at),
                        )
                        .label("_rn"),
                    )
                    .where(QuoteSnapshot.instrument_id.in_(inst_ids))
                    .subquery()
                )
                q_stmt = select(QuoteSnapshot).join(
                    ranked,
                    (QuoteSnapshot.id == ranked.c.id) & (ranked.c._rn == 1),
                )
                for snap in (await session.execute(q_stmt)).scalars().all():
                    latest_quotes[snap.instrument_id] = snap

            triggered_events: list[tuple[str, dict[str, Any]]] = []
            triggered_orgs: set[str] = set()
            for alert, instrument in rows:
                if not instrument:
                    continue

                symbol = instrument.canonical_symbol
                quote = latest_quotes.get(instrument.id)

                if not quote or quote.price is None:
                    continue
                if not quote_is_fresh(quote.observed_at, quote.provider_timestamp):
                    continue  # stale price must not trigger

                price = float(quote.price)
                prev = float(quote.previous_close) if quote.previous_close else None
                threshold = float(alert.threshold) if alert.threshold is not None else None

                if not alert_condition_met(alert.alert_type, threshold, price, prev):
                    continue

                try:
                    async with session.begin_nested():
                        event = await record_alert_trigger(session, alert, symbol, price)
                    if event is None:
                        continue
                    triggered_orgs.add(str(alert.organization_id))
                    total_triggered += 1
                    logger.info(f"Alert {alert.id} TRIGGERED for {symbol} at {price}")

                    if broadcast:
                        user_id = str(alert.user_id)
                        triggered_events.append((
                            f"alerts:{user_id}",
                            {
                                "type": "alert.triggered",
                                "channel": f"alerts:{user_id}",
                                "event_id": str(alert.id),
                                "symbol": symbol,
                                "payload": {
                                    "alert_id": str(alert.id),
                                    "alert_type": alert.alert_type,
                                    "threshold": float(alert.threshold),
                                    "trigger_price": price,
                                    "triggered_at": alert.last_triggered_at.isoformat(),
                                },
                                "ts": datetime.now(UTC).isoformat(),
                                "source": "DATABASE",
                            },
                        ))
                except Exception as e:
                    logger.warning(f"Failed to evaluate alert {alert.id} for {symbol}: {e}")

            if triggered_orgs:
                await session.commit()
                for org_id in triggered_orgs:
                    await invalidate_alerts(org_id)

            for channel, event_payload in triggered_events:
                try:
                    await ws_manager.broadcast(channel, event_payload)
                except Exception as we:
                    logger.warning(f"Failed to broadcast alert: {we}")

            if len(rows) < batch_size:
                break

    return {"checked": total_checked, "triggered": total_triggered}


class AlertEvaluator:
    """In-process polling loop delegating to the canonical ``_evaluate_alerts``."""

    def __init__(self, interval_seconds: int = 60) -> None:
        self.interval_seconds = interval_seconds
        self._running = False
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("AlertEvaluator started.")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("AlertEvaluator stopped.")

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.evaluate_alerts()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error evaluating alerts: {e}")
            await asyncio.sleep(self.interval_seconds)

    async def evaluate_alerts(self, batch_size: int = 500) -> dict[str, int]:
        return await _evaluate_alerts(batch_size=batch_size, broadcast=True)


evaluator = AlertEvaluator()


@shared_task(name="evaluate_market_alerts")
def evaluate_market_alerts() -> dict[str, int]:
    """Durable Celery job to evaluate alerts against canonical DB state."""
    return asyncio.run(_evaluate_alerts(broadcast=True))
