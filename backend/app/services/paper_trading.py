"""Paper Trading Engine Service.

Handles wallet management, MARKET order fills, friction calculations,
position tracking, risk limits, daily loss circuit breakers, and LIMIT orders.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ledger import PaperAccount, PaperLedgerEntry
from app.models.paper_trading import PaperOrder, PaperPosition, PaperWallet
from app.services.market_data_service import MarketDataService
from research.backtesting.cost_model import compute_indian_costs

logger = logging.getLogger(__name__)


def realized_pnl_on_sell(
    qty: Decimal,
    execute_price: Decimal,
    avg_buy_price: Decimal,
    brokerage: Decimal,
    stt: Decimal,
    txn_charges: Decimal,
) -> Decimal:
    """Realized P&L for a sell fill.

    ``execute_price`` is already net of slippage per unit (quote - slippage/qty),
    so slippage is not deducted again here. Deducting it twice understated every
    realized gain and overstated every realized loss by the slippage amount.
    """
    return qty * (execute_price - avg_buy_price) - (brokerage + stt + txn_charges)


async def cancel_pending_order(db: AsyncSession, order_id: str, user_id: str) -> PaperOrder:
    """Cancel one of the caller's PENDING orders and release any margin it reserved.

    Only PENDING orders are cancellable. The previous implementation updated any
    order matching the id, so a filled order could be flipped to CANCELLED and
    its history corrupted. A cancelled LIMIT BUY also releases the cash that
    place_order reserved for it (qty * limit_price); without that the reserved
    amount stayed locked for good and reduced the user's available balance.

    Raises ValueError when the order does not exist, belongs to another user,
    or is no longer pending.
    """
    try:
        oid = uuid.UUID(order_id)
        owner = uuid.UUID(user_id)
    except ValueError as exc:
        raise ValueError("Order not found or you do not have permission to cancel it.") from exc

    res = await db.execute(
        select(PaperOrder)
        .where(PaperOrder.id == oid, PaperOrder.user_id == owner, PaperOrder.status == "PENDING")
        .with_for_update()
    )
    order = res.scalar_one_or_none()
    if order is None:
        raise ValueError("Order not found, not yours, or no longer pending.")

    if order.side == "BUY":
        wallet = await PaperTradingService.get_or_create_wallet(db, user_id, for_update=True)
        reserved = Decimal(str(order.quantity)) * Decimal(str(order.limit_price))
        wallet.locked_margin = max(Decimal("0"), Decimal(str(wallet.locked_margin)) - reserved)

    order.status = "CANCELLED"
    await db.commit()
    return order


class PaperTradingService:
    @staticmethod
    async def get_or_create_wallet(
        db: AsyncSession, user_id: str, for_update: bool = False
    ) -> PaperWallet:
        """Fetch the paper trading wallet for the user, or create one if missing."""
        stmt = select(PaperWallet).where(PaperWallet.user_id == user_id)
        if for_update:
            stmt = stmt.with_for_update()
        res = await db.execute(stmt)
        wallet = res.scalar_one_or_none()

        if not wallet:
            wallet = PaperWallet(
                user_id=user_id,
                balance=Decimal("100000.00"),
                realized_pnl=Decimal("0.00"),
                daily_loss_limit=Decimal("5000.00"),
                last_reset_date=date.today(),
                daily_realized_loss=Decimal("0.00"),
            )
            db.add(wallet)
            await db.commit()
            await db.refresh(wallet)
            logger.info(f"Created new paper trading wallet for user_id={user_id}")

        return wallet

    @staticmethod
    async def get_positions(db: AsyncSession, user_id: str) -> list[dict]:
        """Fetch open positions with real-time mark-to-market unrealized P&L."""
        stmt = select(PaperPosition).where(PaperPosition.user_id == user_id)
        res = await db.execute(stmt)
        positions = res.scalars().all()
        if not positions:
            return []

        symbols = list({p.symbol for p in positions})
        batch_quotes: dict[str, dict] = {}
        try:
            fetched = await MarketDataService.get_batch_quotes(symbols)
            if isinstance(fetched, dict):
                batch_quotes = fetched
        except Exception:
            batch_quotes = {}

        results = []
        for pos in positions:
            symbol = pos.symbol
            qty = pos.quantity
            avg_price = pos.avg_buy_price

            q = batch_quotes.get(symbol) or batch_quotes.get(symbol.upper())
            if q and q.get("price") is not None:
                curr_price = Decimal(str(q["price"]))
            else:
                try:
                    q = await MarketDataService.get_quote(symbol)
                    curr_price = Decimal(str(q["price"])) if q and q.get("price") is not None else avg_price
                except Exception:
                    curr_price = avg_price

            unrealized_pnl = (curr_price - avg_price) * qty
            unrealized_pnl_pct = (
                ((curr_price - avg_price) / avg_price * 100) if avg_price > 0 else Decimal("0.0")
            )

            results.append(
                {
                    "id": str(pos.id),
                    "symbol": symbol,
                    "quantity": float(qty),
                    "avg_buy_price": float(avg_price),
                    "current_price": float(curr_price),
                    "unrealized_pnl": float(round(unrealized_pnl, 2)),
                    "unrealized_pnl_pct": float(round(unrealized_pnl_pct, 4)),
                    "realized_pnl": float(round(pos.realized_pnl, 2)),
                }
            )
        return results

    @staticmethod
    async def get_pnl(db: AsyncSession, user_id: str) -> dict:
        """Compute summary of paper trading wallet, holdings, equity, and P&L."""
        wallet = await PaperTradingService.get_or_create_wallet(db, user_id)

        # Reset daily realized loss if date has changed
        if wallet.last_reset_date != date.today():
            wallet.daily_realized_loss = Decimal("0.00")
            wallet.last_reset_date = date.today()
            await db.commit()

        positions = await PaperTradingService.get_positions(db, user_id)

        total_holdings_value = Decimal("0.0")
        total_unrealized_pnl = Decimal("0.0")

        for pos in positions:
            total_holdings_value += Decimal(str(pos["current_price"])) * Decimal(
                str(pos["quantity"])
            )
            total_unrealized_pnl += Decimal(str(pos["unrealized_pnl"]))

        total_equity = wallet.balance + total_holdings_value
        circuit_breaker_triggered = wallet.daily_realized_loss >= wallet.daily_loss_limit

        return {
            "cash_balance": float(round(wallet.balance, 2)),
            "total_holdings_value": float(round(total_holdings_value, 2)),
            "total_equity": float(round(total_equity, 2)),
            "realized_pnl": float(round(wallet.realized_pnl, 2)),
            "unrealized_pnl": float(round(total_unrealized_pnl, 2)),
            "daily_realized_loss": float(round(wallet.daily_realized_loss, 2)),
            "daily_loss_limit": float(round(wallet.daily_loss_limit, 2)),
            "circuit_breaker_triggered": circuit_breaker_triggered,
        }

    @staticmethod
    async def place_order(
        db: AsyncSession,
        user_id: str,
        symbol: str,
        side: str,
        quantity: float,
        order_type: str,
        limit_price: float | None = None,
        signal_relation: str | None = None,
    ) -> PaperOrder:
        """Place and execute a paper trading order."""
        sym = MarketDataService._normalize_symbol(symbol).upper().strip()
        side = side.upper().strip()
        order_type = order_type.upper().strip()

        if side not in ("BUY", "SELL"):
            raise ValueError("Side must be BUY or SELL")
        if order_type not in ("MARKET", "LIMIT"):
            raise ValueError("Order type must be MARKET or LIMIT")
        import math

        if not math.isfinite(quantity):
            raise ValueError("Quantity must be a finite number")
        if quantity <= 0:
            raise ValueError("Quantity must be greater than zero")
        if limit_price is not None and not math.isfinite(limit_price):
            raise ValueError("Limit price must be a finite number")
        if limit_price is not None and limit_price <= 0:
            raise ValueError("Limit price must be greater than zero")

        # Fast lock-free pre-check for the daily loss limit circuit breaker
        # before issuing any external HTTP/ML calls.
        if side == "BUY":
            pre_wallet = await PaperTradingService.get_or_create_wallet(
                db, user_id, for_update=False
            )
            effective_loss = (
                Decimal("0.00")
                if pre_wallet.last_reset_date != date.today()
                else pre_wallet.daily_realized_loss
            )
            if effective_loss >= pre_wallet.daily_loss_limit:
                raise ValueError(
                    "Daily loss limit circuit breaker triggered. Buy orders are blocked."
                )

        # Perform ALL external I/O (live quotes, mark-to-market, optional ML
        # signal) BEFORE acquiring the FOR UPDATE row lock on PaperWallet so
        # slow upstream APIs never hold DB row locks or exhaust the pool.
        try:
            q = await MarketDataService.get_quote(sym)
            quote_price = Decimal(str(q["price"]))
        except Exception as e:
            logger.error(f"Failed to fetch quote for paper trade {sym}: {e}")
            raise ValueError(f"Could not retrieve live price for {sym}")

        open_positions = await PaperTradingService.get_positions(db, user_id)
        total_holdings_value = sum(
            (Decimal(str(p["current_price"])) * Decimal(str(p["quantity"])) for p in open_positions),
            Decimal("0.0"),
        )

        # Determine signal relation (AGREEMENT, AGAINST, INDEPENDENT) before locking
        if not signal_relation or signal_relation == "AUTO":
            signal_relation = "INDEPENDENT"
            try:
                import asyncio

                from app.services.prediction_engine import get_full_prediction

                pred = await asyncio.wait_for(
                    get_full_prediction(sym, bypass_cache=False), timeout=1.5
                )
                if pred and pred.get("is_computed", False):
                    ens = pred.get("ensemble", {})
                    direction = ens.get("direction", "NEUTRAL")
                    if direction in ("BUY", "STRONG_BUY", "BULLISH"):
                        signal_relation = "AGREEMENT" if side == "BUY" else "AGAINST"
                    elif direction in ("SELL", "STRONG_SELL", "BEARISH"):
                        signal_relation = "AGREEMENT" if side == "SELL" else "AGAINST"
                    else:
                        signal_relation = "INDEPENDENT"
            except Exception as e:
                logger.warning(f"Could not compute signal relation for order symbol={sym}: {e}")

        # Acquire row lock strictly for fast in-DB validation and mutation
        wallet = await PaperTradingService.get_or_create_wallet(db, user_id, for_update=True)

        # Reset daily realized loss if date has changed
        if wallet.last_reset_date != date.today():
            wallet.daily_realized_loss = Decimal("0.00")
            wallet.last_reset_date = date.today()

        # Check daily loss limit circuit breaker
        if side == "BUY" and wallet.daily_realized_loss >= wallet.daily_loss_limit:
            raise ValueError("Daily loss limit circuit breaker triggered. Buy orders are blocked.")

        total_equity = wallet.balance + total_holdings_value
        order_price = (
            Decimal(str(limit_price))
            if order_type == "LIMIT" and limit_price is not None
            else quote_price
        )
        order_value = Decimal(str(quantity)) * order_price

        if side == "BUY" and order_value > Decimal("0.5") * total_equity:
            raise ValueError(
                f"Order size ₹{order_value:,.2f} exceeds risk limit of 50% of portfolio equity (₹{Decimal('0.5') * total_equity:,.2f})"
            )

        # VaR Margin Verification
        var_percentage = Decimal("0.09")
        elm_percentage = Decimal("0.035")
        leverage_multiplier = Decimal("0.0")
        margin_req = (
            order_value * (var_percentage + elm_percentage) * (Decimal("1.0") - leverage_multiplier)
        )

        if side == "BUY":
            available_balance = wallet.balance - wallet.locked_margin
            if margin_req > available_balance:
                raise ValueError(
                    f"Margin requirement (₹{margin_req:,.2f}) exceeds available balance (₹{available_balance:,.2f})"
                )

        qty_dec = Decimal(str(quantity))

        if order_type == "LIMIT":
            if limit_price is None or limit_price <= 0:
                raise ValueError(
                    "Limit price must be specified and greater than zero for LIMIT orders"
                )

            lim_price_dec = Decimal(str(limit_price))
            gross_amount = qty_dec * lim_price_dec

            # Pre-flight checks for LIMIT orders (respect locked margin and pending sells)
            available_for_limit = wallet.balance - wallet.locked_margin
            if side == "BUY" and available_for_limit < gross_amount:
                raise ValueError(
                    f"Insufficient available cash balance for limit order. Required: ₹{gross_amount:,.2f}, Available: ₹{available_for_limit:,.2f}"
                )
            elif side == "SELL":
                pos_stmt = select(PaperPosition).where(
                    PaperPosition.user_id == user_id, PaperPosition.symbol == sym
                )
                pos_res = await db.execute(pos_stmt)
                pos = pos_res.scalar_one_or_none()
                pending_sells_res = await db.execute(
                    select(PaperOrder.quantity).where(
                        PaperOrder.user_id == user_id,
                        PaperOrder.symbol == sym,
                        PaperOrder.side == "SELL",
                        PaperOrder.status == "PENDING",
                    )
                )
                reserved_qty = sum(
                    (Decimal(str(q)) for q in pending_sells_res.scalars().all()),
                    Decimal("0"),
                )
                available_qty = (pos.quantity if pos else Decimal("0")) - reserved_qty
                if not pos or available_qty < qty_dec:
                    raise ValueError(f"Insufficient unreserved holdings of {sym} for limit order.")

            new_order = PaperOrder(
                user_id=user_id,
                symbol=sym,
                side=side,
                quantity=qty_dec,
                price=lim_price_dec,
                order_type="LIMIT",
                limit_price=lim_price_dec,
                status="PENDING",
                net_amount=gross_amount if side == "BUY" else -gross_amount,
                signal_relation=signal_relation,
            )
            if side == "BUY":
                wallet.locked_margin += gross_amount  # Lock full amount for limit buy
            db.add(new_order)
            await db.commit()
            await db.refresh(new_order)
            logger.info(f"Created PENDING limit order for user_id={user_id}, symbol={sym}")
            return new_order

        # MARKET order execution
        cost_breakdown = compute_indian_costs(
            gross_amount=float(qty_dec * quote_price),
            side=side,
            is_delivery=True,
        )

        gross_amount = qty_dec * quote_price
        brokerage = Decimal(str(cost_breakdown["brokerage"]))
        stt = Decimal(str(cost_breakdown["stt"]))
        slippage = Decimal(str(cost_breakdown["slippage"]))
        txn_charges = (
            Decimal(str(cost_breakdown["txn_charge"]))
            + Decimal(str(cost_breakdown["sebi_fee"]))
            + Decimal(str(cost_breakdown["gst"]))
            + Decimal(str(cost_breakdown["stamp_duty"]))
        )

        if side == "BUY":
            execute_price = quote_price + (slippage / qty_dec)
            net_amount = gross_amount + brokerage + stt + slippage + txn_charges

            available_cash = wallet.balance - (wallet.locked_margin or Decimal("0.00"))
            if available_cash < net_amount:
                raise ValueError(
                    f"Insufficient cash balance. Required: ₹{net_amount:,.2f}, Available: ₹{available_cash:,.2f}"
                )

            wallet.balance -= net_amount

            # Update position
            pos_stmt = select(PaperPosition).where(
                PaperPosition.user_id == user_id, PaperPosition.symbol == sym
            )
            pos_res = await db.execute(pos_stmt)
            pos = pos_res.scalar_one_or_none()

            if pos:
                new_qty = pos.quantity + qty_dec
                new_avg = (pos.quantity * pos.avg_buy_price + qty_dec * execute_price) / new_qty
                pos.quantity = new_qty
                pos.avg_buy_price = new_avg
            else:
                pos = PaperPosition(
                    user_id=user_id,
                    symbol=sym,
                    quantity=qty_dec,
                    avg_buy_price=execute_price,
                    realized_pnl=Decimal("0.00"),
                )
                db.add(pos)

        else:  # SELL
            execute_price = quote_price - (slippage / qty_dec)
            net_amount = gross_amount - brokerage - stt - slippage - txn_charges

            pos_stmt = select(PaperPosition).where(
                PaperPosition.user_id == user_id, PaperPosition.symbol == sym
            )
            pos_res = await db.execute(pos_stmt)
            pos = pos_res.scalar_one_or_none()

            if not pos or pos.quantity < qty_dec:
                raise ValueError(
                    f"Insufficient holdings of {sym} to sell. Owned: {pos.quantity if pos else 0}"
                )

            wallet.balance += net_amount

            realized = realized_pnl_on_sell(
                qty_dec, execute_price, pos.avg_buy_price, brokerage, stt, txn_charges
            )
            wallet.realized_pnl += realized
            pos.realized_pnl += realized

            if realized < 0:
                wallet.daily_realized_loss += abs(realized)

            pos.quantity -= qty_dec
            if pos.quantity <= 0:
                await db.delete(pos)

        new_order = PaperOrder(
            user_id=user_id,
            symbol=sym,
            side=side,
            quantity=qty_dec,
            price=execute_price,
            order_type="MARKET",
            status="FILLED",
            brokerage=brokerage,
            stt=stt,
            slippage=slippage,
            net_amount=net_amount,
            signal_relation=signal_relation,
        )

        db.add(new_order)
        await db.flush()  # So we get new_order.id

        account_stmt = select(PaperAccount).where(PaperAccount.user_id == user_id)
        account_res = await db.execute(account_stmt)
        account = account_res.scalar_one_or_none()

        if account:
            # Add double entry using exact Decimal arithmetic (never float)
            entry_amount = -net_amount if side == "BUY" else net_amount
            ledger_entry = PaperLedgerEntry(
                account_id=account.id,
                entry_type="TRADE_EXECUTION",
                amount=entry_amount,
                currency="INR",
                reference_type="PAPER_ORDER",
                reference_id=str(new_order.id),
            )
            db.add(ledger_entry)

        await db.commit()
        await db.refresh(new_order)

        logger.info(
            f"Executed MARKET order for user_id={user_id}, symbol={sym}, side={side}, net_amount={net_amount}"
        )
        return new_order

    @staticmethod
    async def check_and_execute_limit_orders(
        db: AsyncSession, symbol: str, current_price: Decimal
    ) -> int:
        """Scan PENDING limit orders for symbol and fill them if price triggers are met."""
        sym = MarketDataService._normalize_symbol(symbol).upper().strip()

        # Query pending orders
        # Lock the rows we may fill. Without this, two concurrent price ticks can
        # both read the same PENDING order and fill it twice. SKIP LOCKED leaves
        # rows another worker is already filling to that worker.
        stmt = (
            select(PaperOrder)
            .where(PaperOrder.symbol == sym, PaperOrder.status == "PENDING")
            .with_for_update(skip_locked=True)
        )
        res = await db.execute(stmt)
        pending_orders = res.scalars().all()

        triggered_orders = [
            order
            for order in pending_orders
            if (order.side == "BUY" and current_price <= order.limit_price)
            or (order.side == "SELL" and current_price >= order.limit_price)
        ]

        # Batch-load wallets, positions, and accounts for all distinct triggered
        # users to eliminate N+1 queries inside the execution loop.
        wallets_by_user: dict[uuid.UUID, PaperWallet] = {}
        positions_by_user: dict[uuid.UUID, PaperPosition] = {}
        accounts_by_user: dict[uuid.UUID, PaperAccount] = {}
        triggered_user_ids = list({order.user_id for order in triggered_orders})
        if triggered_user_ids:
            wallet_res = await db.execute(
                select(PaperWallet)
                .where(PaperWallet.user_id.in_(triggered_user_ids))
                .with_for_update()
            )
            for w in wallet_res.scalars().all():
                wallets_by_user[w.user_id] = w

            pos_res_batch = await db.execute(
                select(PaperPosition)
                .where(
                    PaperPosition.user_id.in_(triggered_user_ids),
                    PaperPosition.symbol == sym,
                )
                .with_for_update()
            )
            for p in pos_res_batch.scalars().all():
                positions_by_user[p.user_id] = p

            acct_res_batch = await db.execute(
                select(PaperAccount).where(PaperAccount.user_id.in_(triggered_user_ids))
            )
            for a in acct_res_batch.scalars().all():
                accounts_by_user[a.user_id] = a

        filled_count = 0
        cancelled_count = 0
        for order in triggered_orders:
            # Execute the order
            wallet = wallets_by_user.get(order.user_id)
            if wallet is None:
                wallet = await PaperTradingService.get_or_create_wallet(
                    db, order.user_id, for_update=True
                )
                wallets_by_user[order.user_id] = wallet
            qty_dec = order.quantity
            limit_price_dec = order.limit_price

            cost_breakdown = compute_indian_costs(
                gross_amount=float(qty_dec * limit_price_dec),
                side=order.side,
                is_delivery=True,
            )

            gross_amount = qty_dec * limit_price_dec
            brokerage = Decimal(str(cost_breakdown["brokerage"]))
            stt = Decimal(str(cost_breakdown["stt"]))
            slippage = Decimal(str(cost_breakdown["slippage"]))
            txn_charges = (
                Decimal(str(cost_breakdown["txn_charge"]))
                + Decimal(str(cost_breakdown["sebi_fee"]))
                + Decimal(str(cost_breakdown["gst"]))
                + Decimal(str(cost_breakdown["stamp_duty"]))
            )

            if order.side == "BUY":
                execute_price = limit_price_dec + (slippage / qty_dec)
                net_amount = gross_amount + brokerage + stt + slippage + txn_charges

                if wallet.balance < net_amount:
                    order.status = "CANCELLED"
                    wallet.locked_margin = max(Decimal("0.00"), wallet.locked_margin - gross_amount)
                    cancelled_count += 1
                    logger.warning(
                        f"Cancelled limit BUY order {order.id} due to insufficient funds."
                    )
                    continue

                wallet.balance -= net_amount
                wallet.locked_margin = max(Decimal("0.00"), wallet.locked_margin - gross_amount)

                pos = positions_by_user.get(order.user_id)
                if pos:
                    new_qty = pos.quantity + qty_dec
                    new_avg = (pos.quantity * pos.avg_buy_price + qty_dec * execute_price) / new_qty
                    pos.quantity = new_qty
                    pos.avg_buy_price = new_avg
                else:
                    pos = PaperPosition(
                        user_id=order.user_id,
                        symbol=sym,
                        quantity=qty_dec,
                        avg_buy_price=execute_price,
                        realized_pnl=Decimal("0.00"),
                    )
                    db.add(pos)
                    positions_by_user[order.user_id] = pos
            else:  # SELL
                execute_price = limit_price_dec - (slippage / qty_dec)
                net_amount = gross_amount - brokerage - stt - slippage - txn_charges

                pos = positions_by_user.get(order.user_id)
                if not pos or pos.quantity < qty_dec:
                    order.status = "CANCELLED"
                    cancelled_count += 1
                    logger.warning(
                        f"Cancelled limit SELL order {order.id} due to insufficient holdings."
                    )
                    continue

                wallet.balance += net_amount

                realized = realized_pnl_on_sell(
                    qty_dec, execute_price, pos.avg_buy_price, brokerage, stt, txn_charges
                )
                wallet.realized_pnl += realized
                pos.realized_pnl += realized

                if realized < 0:
                    wallet.daily_realized_loss += abs(realized)

                pos.quantity -= qty_dec
                if pos.quantity <= 0:
                    await db.delete(pos)
                    positions_by_user.pop(order.user_id, None)

            # Update order details
            order.status = "FILLED"
            order.price = execute_price
            order.brokerage = brokerage
            order.stt = stt
            order.slippage = slippage
            order.net_amount = net_amount

            order.timestamp = datetime.now(UTC)
            filled_count += 1
            logger.info(
                f"FILLED pending limit order {order.id} for user {order.user_id} at {execute_price}"
            )

            account = accounts_by_user.get(order.user_id)
            if account:
                entry_amount = -net_amount if order.side == "BUY" else net_amount
                ledger_entry = PaperLedgerEntry(
                    account_id=account.id,
                    entry_type="TRADE_EXECUTION",
                    amount=entry_amount,
                    currency="INR",
                    reference_type="PAPER_ORDER",
                    reference_id=str(order.id),
                )
                db.add(ledger_entry)

        if filled_count > 0 or cancelled_count > 0:
            await db.commit()

        return filled_count

    @staticmethod
    async def get_history(
        db: AsyncSession, user_id: str, limit: int = 50, offset: int = 0
    ) -> list[dict]:
        """Fetch paginated executed and pending orders log for the user."""
        safe_limit = min(max(1, limit), 200)
        safe_offset = max(0, offset)
        stmt = (
            select(PaperOrder)
            .where(PaperOrder.user_id == user_id)
            .order_by(PaperOrder.timestamp.desc())
            .limit(safe_limit)
            .offset(safe_offset)
        )
        res = await db.execute(stmt)
        orders = res.scalars().all()

        return [
            {
                "id": str(o.id),
                "symbol": o.symbol,
                "side": o.side,
                "quantity": float(o.quantity),
                "price": float(o.price),
                "order_type": o.order_type,
                "limit_price": float(o.limit_price) if o.limit_price is not None else None,
                "status": o.status,
                "brokerage": float(o.brokerage),
                "stt": float(o.stt),
                "slippage": float(o.slippage),
                "net_amount": float(o.net_amount),
                "signal_relation": o.signal_relation,
                "timestamp": o.timestamp.isoformat(),
            }
            for o in orders
        ]

    @staticmethod
    async def reset_wallet(db: AsyncSession, user_id: str) -> dict:
        """Reset the virtual paper wallet back to starting balance of ₹1,00,000 and close positions."""
        # Acquire row lock on wallet BEFORE deleting orders/positions to prevent concurrent order races
        stmt = select(PaperWallet).where(PaperWallet.user_id == user_id).with_for_update()
        res = await db.execute(stmt)
        wallet = res.scalar_one_or_none()

        # Delete positions
        del_pos_stmt = delete(PaperPosition).where(PaperPosition.user_id == user_id)
        await db.execute(del_pos_stmt)

        # Delete orders
        del_ord_stmt = delete(PaperOrder).where(PaperOrder.user_id == user_id)
        await db.execute(del_ord_stmt)

        if wallet:
            wallet.balance = Decimal("100000.00")
            wallet.locked_margin = Decimal("0.00")
            wallet.realized_pnl = Decimal("0.00")
            wallet.daily_realized_loss = Decimal("0.00")
            wallet.last_reset_date = date.today()
        else:
            wallet = PaperWallet(
                user_id=user_id,
                balance=Decimal("100000.00"),
                realized_pnl=Decimal("0.00"),
                daily_loss_limit=Decimal("5000.00"),
                last_reset_date=date.today(),
                daily_realized_loss=Decimal("0.00"),
            )
            db.add(wallet)

        await db.commit()
        await db.refresh(wallet)
        logger.info(f"Reset paper trading wallet for user_id={user_id}")
        return await PaperTradingService.get_pnl(db, user_id)
