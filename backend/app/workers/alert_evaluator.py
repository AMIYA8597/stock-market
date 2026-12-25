import asyncio
import logging

from sqlalchemy import desc, select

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

    async def evaluate_alerts(self):
        async with async_session_factory() as session:
            stmt = (
                select(Alert, Instrument)
                .outerjoin(Instrument, Instrument.canonical_symbol == Alert.symbol)
                .where(Alert.is_active.is_(True))
            )
            result = await session.execute(stmt)
            rows = result.all()

            for alert, instrument in rows:
                if not instrument:
                    continue  # No matching instrument for this alert's symbol yet.

                symbol = instrument.canonical_symbol

                try:
                    # Fetch latest quote snapshot from DB
                    quote_stmt = (
                        select(QuoteSnapshot)
                        .where(QuoteSnapshot.instrument_id == instrument.id)
                        .order_by(desc(QuoteSnapshot.observed_at))
                        .limit(1)
                    )
                    quote_result = await session.execute(quote_stmt)
                    quote = quote_result.scalar_one_or_none()

                    if not quote or quote.price is None:
                        continue
                    if not quote_is_fresh(quote.observed_at, quote.provider_timestamp):
                        continue  # stale price must not trigger

                    price = float(quote.price)
                    prev = float(quote.previous_close) if quote.previous_close else None
                    threshold = float(alert.threshold) if alert.threshold is not None else None

                    if alert_condition_met(alert.alert_type, threshold, price, prev):
                        await record_alert_trigger(session, alert, symbol, price)
                        await session.commit()
                        logger.info(f"Alert {alert.id} TRIGGERED for {symbol} at {price}")

                except Exception as e:
                    # Keep the session usable for the remaining alerts.
                    await session.rollback()
                    logger.warning(f"Failed to evaluate alert {alert.id} for {symbol}: {e}")


evaluator = AlertEvaluator()
