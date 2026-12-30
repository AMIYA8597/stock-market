import asyncio
import logging
from datetime import UTC, datetime

from celery import shared_task
from sqlalchemy import desc, func, select

from app.core.cache import invalidate_alerts
from app.core.websocket_manager import ws_manager
from app.database.connection import async_session_factory
from app.models.alerts import Alert
from app.models.instrument import Instrument
from app.models.market import QuoteSnapshot
from app.services.alert_rules import (
    alert_condition_met,
    quote_is_fresh,
    record_alert_trigger,
)

logger = logging.getLogger(__name__)

async def _evaluate_alerts(batch_size: int = 500):
    offset = 0
    while True:
        async with async_session_factory() as session:
            stmt = (
                select(Alert, Instrument)
                .outerjoin(Instrument, Instrument.canonical_symbol == Alert.symbol)
                .where(Alert.is_active.is_(True))
                .order_by(Alert.id)
                .limit(batch_size)
                .offset(offset)
                .with_for_update(of=Alert, skip_locked=True)
            )
            result = await session.execute(stmt)
            rows = result.all()

            if not rows:
                break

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

            triggered_events: list[tuple[str, dict]] = []
            triggered_orgs: set[str] = set()
            triggered_count = 0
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
                    triggered_count += 1
                    logger.info(f"Alert {alert.id} TRIGGERED for {symbol} at {price}")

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
            offset += max(0, len(rows) - triggered_count)

@shared_task(name="evaluate_market_alerts")
def evaluate_market_alerts():
    """Durable job to evaluate alerts against canonical DB state."""
    asyncio.run(_evaluate_alerts())
