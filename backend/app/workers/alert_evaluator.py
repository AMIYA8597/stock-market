import asyncio
import logging

from sqlalchemy import desc, func, select

from app.core.cache import invalidate_alerts
from app.database.connection import async_session_factory
from app.models.alerts import Alert
from app.models.market import Instrument, QuoteSnapshot
from app.services.alert_rules import (
    alert_condition_met,
    quote_is_fresh,
    record_alert_trigger,
)

logger = logging.getLogger(__name__)


class AlertEvaluator:
    def __init__(self, interval_seconds: int = 60):
        self.interval_seconds = interval_seconds
        self._running = False
        self._task = None

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("AlertEvaluator started.")

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("AlertEvaluator stopped.")

    async def _run_loop(self):
        while self._running:
            try:
                await self.evaluate_alerts()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error evaluating alerts: {e}")
            await asyncio.sleep(self.interval_seconds)

    async def evaluate_alerts(self, batch_size: int = 500):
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

                triggered_orgs: set[str] = set()
                triggered_count = 0
                for alert, instrument in rows:
                    if not instrument:
                        continue  # No matching instrument for this alert's symbol yet.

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
                        if event is not None:
                            triggered_orgs.add(str(alert.organization_id))
                            triggered_count += 1
                            logger.info(f"Alert {alert.id} TRIGGERED for {symbol} at {price}")
                    except Exception as e:
                        logger.warning(f"Failed to record alert {alert.id} for {symbol}: {e}")

                if triggered_orgs:
                    await session.commit()
                    for org_id in triggered_orgs:
                        await invalidate_alerts(org_id)

                if len(rows) < batch_size:
                    break
                # Triggered rows became inactive, so only advance by untouched rows
                offset += max(0, len(rows) - triggered_count)


evaluator = AlertEvaluator()
