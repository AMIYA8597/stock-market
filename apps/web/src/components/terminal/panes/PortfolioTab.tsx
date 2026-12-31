/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unused-vars, prefer-const, react-hooks/exhaustive-deps, react/no-unescaped-entities, react/display-name */
"use client";

import { useEffect, useMemo, useState } from "react";
import { ConfirmDialog, ListEmptyState, SkeletonTable, createLogger, optimisticUpdateById, runOptimistic } from "@neuroquant/ui";

const log = createLogger("PortfolioTab");
import { useTradingStore } from "@/stores/tradingStore";
import { useToastStore } from "@/stores/toast-store";
import { paperTradingApi } from "@/lib/api-client";
import { contractsApi } from "@/lib/contracts-api";
import { usePriceFeed } from "@/hooks/usePriceFeed";
import { useOrderHistory } from "@/hooks/use-order-history";
import { safeFormat } from "@/lib/formatters";

interface PortfolioTabProps {
  symbol: string | undefined;
}

export default function PortfolioTab({ symbol }: PortfolioTabProps): JSX.Element {
  const { tradingMode } = useTradingStore();
  const { orders: sessionOrders } = useOrderHistory();
  
  const [activeTab, setActiveTab] = useState<"positions" | "orders" | "history">("positions");

  // Paper state variables (null until backend responds — no fabricated cash defaults)
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [paperPnl, setPaperPnl] = useState<any | null>(null);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [paperPositions, setPaperPositions] = useState<any[]>([]);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [paperHistory, setPaperHistory] = useState<any[]>([]);

  // Live state variables
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [liveHoldings, setLiveHoldings] = useState<any[]>([]);
  const [liveCash, setLiveCash] = useState<number | null>(null);

  const [loading, setLoading] = useState<boolean>(true);

  // Fetch portfolio data depending on active mode
  const loadPortfolioData = async () => {
    try {
      if (tradingMode === "PAPER") {
        const [pnlRes, posRes, histRes] = await Promise.all([
          paperTradingApi.getPnl(),
          paperTradingApi.getPositions(),
          paperTradingApi.getHistory(),
        ]);
        setPaperPnl(pnlRes);
        setPaperPositions(posRes || []);
        setPaperHistory(histRes || []);
      } else {
        const holdingsRes = await contractsApi.getPortfolioHoldings();
        setLiveHoldings(holdingsRes.holdings || []);
        const wallet = await contractsApi.getWalletBalance();
        setLiveCash(typeof wallet.wallet_balance === "number" && Number.isFinite(wallet.wallet_balance) ? wallet.wallet_balance : null);
      }
    } catch (e) {
      log.error("Failed to load portfolio data", e);
    } finally {
      setLoading(false);
    }
  };

  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    setLoading(true);
    void loadPortfolioData();
    const interval = setInterval(loadPortfolioData, 3000);
    return () => clearInterval(interval);
  }, [tradingMode, symbol]);

  // WebSocket Price Feed subscription for live MTM calculation
  const paperSymbols = useMemo(() => paperPositions.map((pos) => pos.symbol), [paperPositions]);
  const { ticks: paperTicks } = usePriceFeed(paperSymbols);

  const liveSymbols = useMemo(() => liveHoldings.map((h) => h.symbol), [liveHoldings]);
  const { ticks: liveTicks } = usePriceFeed(liveSymbols);

  // Compute live prices and unrealized MTM P&L
  const computedPaperPositions = useMemo(() => {
    return paperPositions.map((pos) => {
      const tick = paperTicks.get(pos.symbol.toUpperCase());
      const current_price = tick ? tick.price : pos.current_price;
      const unrealized_pnl = pos.quantity * (current_price - pos.avg_buy_price);
      const unrealized_pnl_pct = pos.avg_buy_price > 0 ? ((current_price - pos.avg_buy_price) / pos.avg_buy_price) * 100 : 0;
      return {
        ...pos,
        current_price,
        unrealized_pnl,
        unrealized_pnl_pct,
      };
    });
  }, [paperPositions, paperTicks]);

  const computedLiveHoldings = useMemo(() => {
    return liveHoldings.map((h) => {
      const tick = liveTicks.get(h.symbol.toUpperCase());
      const ltp = tick ? tick.price : h.ltp;
      const unrealized_pnl = h.quantity * (ltp - h.avg_buy_price);
      return {
        ...h,
        ltp,
        unrealized_pnl,
      };
    });
  }, [liveHoldings, liveTicks]);

  const totalPaperUnrealizedPnl = useMemo(() => {
    return computedPaperPositions.reduce((sum, pos) => sum + pos.unrealized_pnl, 0);
  }, [computedPaperPositions]);

  const totalLiveUnrealizedPnl = useMemo(() => {
    return computedLiveHoldings.reduce((sum, h) => sum + h.unrealized_pnl, 0);
  }, [computedLiveHoldings]);

  // Order filtration (Pending vs Finished)
  const pendingPaperOrders = useMemo(() => {
    return paperHistory.filter((o) => o.status === "PENDING");
  }, [paperHistory]);

  const finishedPaperTrades = useMemo(() => {
    return paperHistory.filter((o) => o.status !== "PENDING");
  }, [paperHistory]);

  const [pendingCancel, setPendingCancel] = useState<{ orderId: string; symbol: string } | null>(null);
  const [confirmResetOpen, setConfirmResetOpen] = useState(false);

  // Actions
  const executeCancelOrder = async (orderId: string, symbol: string) => {
    const previousStatus = paperHistory.find((o) => o.id === orderId)?.status ?? "PENDING";
    setPendingCancel(null);
    await runOptimistic({
      snapshot: () => previousStatus,
      apply: () =>
        setPaperHistory((prev) =>
          optimisticUpdateById(prev, orderId, { status: "CANCELLED" })
        ),
      commit: () => paperTradingApi.cancelOrder(orderId, symbol),
      rollback: (prevStatus) =>
        setPaperHistory((prev) =>
          optimisticUpdateById(prev, orderId, { status: prevStatus })
        ),
      onSuccess: () => {
        useToastStore.getState().pushToast({
          title: "Order cancelled",
          message: `Cancelled pending limit order for ${symbol}.`,
          tone: "success",
        });
        void loadPortfolioData();
      },
      onError: (e) => {
        useToastStore.getState().pushToast({
          title: "Failed to cancel order",
          message: e instanceof Error ? e.message : String(e),
          tone: "error",
        });
      },
    });
  };

  const executeResetWallet = async () => {
    setConfirmResetOpen(false);
    try {
      setLoading(true);
      await paperTradingApi.resetWallet();
      useToastStore.getState().pushToast({
        title: "Paper wallet reset",
        message: "Open positions were closed and balance reset to ₹1,00,000.",
        tone: "success",
      });
      await loadPortfolioData();
    } catch (e) {
      useToastStore.getState().pushToast({
        title: "Failed to reset wallet",
        message: e instanceof Error ? e.message : String(e),
        tone: "error",
      });
    } finally {
      setLoading(false);
    }
  };

  const handleCancelOrder = (orderId: string, symbol: string) => {
    setPendingCancel({ orderId, symbol });
  };

  const handleResetWallet = () => {
    setConfirmResetOpen(true);
  };

  // UI calculations — total_holdings_value / live market value already includes unrealized P&L
  const cash = tradingMode === "PAPER" ? (paperPnl?.cash_balance ?? null) : liveCash;
  const unrealizedPnl = tradingMode === "PAPER" ? totalPaperUnrealizedPnl : totalLiveUnrealizedPnl;
  const realizedPnl = tradingMode === "PAPER" ? (paperPnl?.realized_pnl ?? 0) : 0;
  const livePaperHoldingsValue = useMemo(
    () => computedPaperPositions.reduce((sum, pos) => sum + Number(pos.quantity ?? 0) * Number(pos.current_price ?? 0), 0),
    [computedPaperPositions],
  );
  const liveBrokerHoldingsValue = useMemo(
    () => computedLiveHoldings.reduce((sum, h) => sum + Number(h.quantity ?? 0) * Number(h.ltp ?? 0), 0),
    [computedLiveHoldings],
  );
  const totalAssets =
    cash === null
      ? null
      : cash + (tradingMode === "PAPER" ? livePaperHoldingsValue : liveBrokerHoldingsValue);

  return (
    <div className="flex flex-col gap-3 w-full text-xs">
      {/* Capital Status Cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <div className="rounded border border-[var(--nq-border)] glass-panel glow-hover fade-in p-2" style={{ animationDelay: '50ms' }}>
          <p className="text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold">Available Cash</p>
          <p className="text-xs font-bold font-mono text-[var(--nq-text-primary)]">{cash !== null ? `₹${safeFormat(cash, 2)}` : "--"}</p>
        </div>
        <div className="rounded border border-[var(--nq-border)] glass-panel glow-hover fade-in p-2" style={{ animationDelay: '100ms' }}>
          <p className="text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold">Unrealized MTM P&L</p>
          <p className={`text-xs font-bold font-mono ${unrealizedPnl >= 0 ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>
            {unrealizedPnl >= 0 ? "+" : ""}₹{safeFormat(unrealizedPnl, 2)}
          </p>
        </div>
        <div className="rounded border border-[var(--nq-border)] glass-panel glow-hover fade-in p-2" style={{ animationDelay: '150ms' }}>
          <p className="text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold">Realized P&L</p>
          <p className={`text-xs font-bold font-mono ${realizedPnl >= 0 ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>
            {realizedPnl >= 0 ? "+" : ""}₹{safeFormat(realizedPnl, 2)}
          </p>
        </div>
        <div className="relative rounded border border-[var(--nq-border)] glass-panel glow-hover fade-in p-2 flex justify-between items-center pr-3" style={{ animationDelay: '200ms' }}>
          <div>
            <p className="text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold">Total Account Value</p>
            <p className="text-xs font-bold font-mono text-[var(--nq-text-primary)]">{totalAssets !== null ? `₹${safeFormat(totalAssets, 2)}` : "--"}</p>
          </div>
          {tradingMode === "PAPER" && (
            <button
              onClick={handleResetWallet}
              className="rounded border border-[#FF3B5C]/40 bg-[rgba(255,59,92,0.08)] px-2 py-3 md:py-1 min-h-[44px] md:min-h-0 min-w-[44px] md:min-w-0 text-[8px] font-bold uppercase text-[#FF3B5C] hover:bg-[rgba(255,59,92,0.18)] transition"
              title="Reset capital back to ₹1,00,000 and close open positions"
            >
              Reset
            </button>
          )}
        </div>
      </div>

      {/* Pane Sub-Tabs selection (TradingView Style) */}
      <div className="flex border-b border-[var(--nq-border)] gap-2 pb-1 mb-1 font-mono text-[10px] overflow-x-auto custom-scrollbar">
        <button
          onClick={() => setActiveTab("positions")}
          className={`px-3 py-3 md:py-1 min-h-[44px] md:min-h-0 whitespace-nowrap font-semibold uppercase transition-colors border-b-2 ${
            activeTab === "positions"
              ? "border-[var(--nq-accent-cyan)] text-[var(--nq-text-primary)]"
              : "border-transparent text-[var(--nq-text-secondary)] hover:text-[var(--nq-text-primary)]"
          }`}
        >
          Open Positions ({tradingMode === "PAPER" ? computedPaperPositions.length : computedLiveHoldings.length})
        </button>
        <button
          onClick={() => setActiveTab("orders")}
          className={`px-3 py-3 md:py-1 min-h-[44px] md:min-h-0 whitespace-nowrap font-semibold uppercase transition-colors border-b-2 ${
            activeTab === "orders"
              ? "border-[var(--nq-accent-cyan)] text-[var(--nq-text-primary)]"
              : "border-transparent text-[var(--nq-text-secondary)] hover:text-[var(--nq-text-primary)]"
          }`}
        >
          Order Book ({tradingMode === "PAPER" ? pendingPaperOrders.length : sessionOrders.length})
        </button>
        <button
          onClick={() => setActiveTab("history")}
          className={`px-3 py-3 md:py-1 min-h-[44px] md:min-h-0 whitespace-nowrap font-semibold uppercase transition-colors border-b-2 ${
            activeTab === "history"
              ? "border-[var(--nq-accent-cyan)] text-[var(--nq-text-primary)]"
              : "border-transparent text-[var(--nq-text-secondary)] hover:text-[var(--nq-text-primary)]"
          }`}
        >
          Trade History ({tradingMode === "PAPER" ? finishedPaperTrades.length : 0})
        </button>
      </div>

      {/* Tab Panels */}
      <div className="min-h-[140px] max-h-[220px] overflow-y-auto overflow-x-auto ds-scrollable pr-1">
        {loading ? (
          <SkeletonTable rows={3} columns={5} label="Syncing trading account data" />
        ) : (
          <>
            {/* Open Positions Panel */}
            {activeTab === "positions" && (
              <table className="w-full text-left font-mono">
                <thead>
                  <tr className="border-b border-[var(--nq-border)] text-[var(--nq-text-muted)] uppercase tracking-wider text-[8px]">
                    <th className="pb-1.5">Symbol</th>
                    <th className="pb-1.5 text-right">Qty</th>
                    <th className="pb-1.5 text-right">Avg Price</th>
                    <th className="pb-1.5 text-right">LTP (Live)</th>
                    <th className="pb-1.5 text-right">Current Value</th>
                    <th className="pb-1.5 text-right">Realized P&L</th>
                    <th className="pb-1.5 text-right">Unrealized MTM P&L</th>
                  </tr>
                </thead>
                <tbody>
                  {tradingMode === "PAPER" ? (
                    computedPaperPositions.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="py-3">
                          <ListEmptyState
                            compact
                            title="No open simulated positions"
                            description="Submit a paper order from the AI Signal panel to open a position."
                          />
                        </td>
                      </tr>
                    ) : (
                      computedPaperPositions.map((pos) => {
                        const currentVal = pos.quantity * pos.current_price;
                        return (
                          <tr key={pos.id} className="border-b border-[rgba(255,255,255,0.03)] hover:bg-[rgba(255,255,255,0.015)] transition-colors">
                            <td className="py-2 font-bold text-[var(--nq-text-primary)]">{pos.symbol}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">{pos.quantity.toLocaleString()}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(pos.avg_buy_price, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-primary)] font-bold">₹{safeFormat(pos.current_price, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(currentVal, 2)}</td>
                            <td className={`py-2 text-right font-semibold ${pos.realized_pnl >= 0 ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>
                              ₹{safeFormat(pos.realized_pnl, 2)}
                            </td>
                            <td className={`py-2 text-right font-bold ${pos.unrealized_pnl >= 0 ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>
                              {pos.unrealized_pnl >= 0 ? "+" : ""}₹{safeFormat(pos.unrealized_pnl, 2)} ({pos.unrealized_pnl_pct.toFixed(2)}%)
                            </td>
                          </tr>
                        );
                      })
                    )
                  ) : (
                    computedLiveHoldings.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="py-3">
                          <ListEmptyState
                            compact
                            title="No open live positions"
                            description="Live holdings will appear here once synced with a connected broker."
                          />
                        </td>
                      </tr>
                    ) : (
                      computedLiveHoldings.map((h, i) => {
                        const currentVal = h.quantity * h.ltp;
                        return (
                          <tr key={i} className="border-b border-[rgba(255,255,255,0.03)] hover:bg-[rgba(255,255,255,0.015)] transition-colors">
                            <td className="py-2 font-bold text-[var(--nq-text-primary)]">{h.symbol}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">{h.quantity}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(h.avg_buy_price, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-primary)] font-bold">₹{safeFormat(h.ltp, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(currentVal, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">--</td>
                            <td className={`py-2 text-right font-bold ${h.unrealized_pnl >= 0 ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>
                              {h.unrealized_pnl >= 0 ? "+" : ""}₹{safeFormat(h.unrealized_pnl, 2)}
                            </td>
                          </tr>
                        );
                      })
                    )
                  )}
                </tbody>
              </table>
            )}

            {/* Order Book Panel */}
            {activeTab === "orders" && (
              <table className="w-full text-left font-mono">
                <thead>
                  <tr className="border-b border-[var(--nq-border)] text-[var(--nq-text-muted)] uppercase tracking-wider text-[8px]">
                    <th className="pb-1.5">Submitted</th>
                    <th className="pb-1.5">Symbol</th>
                    <th className="pb-1.5">Side</th>
                    <th className="pb-1.5">Type</th>
                    <th className="pb-1.5 text-right">Qty</th>
                    <th className="pb-1.5 text-right">Limit Price</th>
                    <th className="pb-1.5 text-right">Est. Value</th>
                    <th className="pb-1.5">Status</th>
                    <th className="pb-1.5 text-center">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {tradingMode === "PAPER" ? (
                    pendingPaperOrders.length === 0 ? (
                      <tr>
                        <td colSpan={9} className="py-3">
                          <ListEmptyState
                            compact
                            title="No pending limit orders"
                            description="Unfilled limit orders will appear here with instant cancel controls."
                          />
                        </td>
                      </tr>
                    ) : (
                      pendingPaperOrders.map((ord) => {
                        const notional = ord.quantity * (ord.limit_price || ord.price);
                        return (
                          <tr key={ord.id} className="border-b border-[rgba(255,255,255,0.03)] hover:bg-[rgba(255,255,255,0.015)] transition-colors">
                            <td className="py-2 text-[var(--nq-text-secondary)]">{new Date(ord.timestamp).toLocaleTimeString()}</td>
                            <td className="py-2 font-bold text-[var(--nq-text-primary)]">{ord.symbol}</td>
                            <td className={`py-2 font-bold ${ord.side === "BUY" ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>{ord.side}</td>
                            <td className="py-2 text-[var(--nq-text-secondary)]">{ord.order_type}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">{ord.quantity.toLocaleString()}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(ord.limit_price || ord.price, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(notional, 2)}</td>
                            <td className="py-2">
                              <span className="rounded bg-[rgba(255,184,0,0.1)] text-[#FFB800] border border-[#FFB800]/25 px-1.5 py-0.5 text-[8px] font-bold uppercase">
                                {ord.status}
                              </span>
                            </td>
                            <td className="py-2 text-center">
                              <button
                                type="button"
                                onClick={() => handleCancelOrder(ord.id, ord.symbol)}
                                className="rounded bg-[rgba(255,59,92,0.15)] text-[#FF3B5C] border border-[#FF3B5C]/35 px-2 py-2 md:py-0.5 min-h-[44px] md:min-h-0 text-[9px] font-bold uppercase hover:bg-[rgba(255,59,92,0.25)] transition"
                              >
                                Cancel
                              </button>
                            </td>
                          </tr>
                        );
                      })
                    )
                  ) : (
                    sessionOrders.length === 0 ? (
                      <tr>
                        <td colSpan={9} className="py-3">
                          <ListEmptyState
                            compact
                            title="No pending live orders"
                            description="Orders placed in this live session will appear here."
                          />
                        </td>
                      </tr>
                    ) : (
                      sessionOrders.map((ord, idx) => {
                        const notional = ord.quantity * ord.price;
                        return (
                          <tr key={idx} className="border-b border-[rgba(255,255,255,0.03)] hover:bg-[rgba(255,255,255,0.015)] transition-colors">
                            <td className="py-2 text-[var(--nq-text-secondary)]">{new Date(ord.timestamp).toLocaleTimeString()}</td>
                            <td className="py-2 font-bold text-[var(--nq-text-primary)]">{ord.symbol}</td>
                            <td className={`py-2 font-bold ${ord.type === "BUY" ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>{ord.type}</td>
                            <td className="py-2 text-[var(--nq-text-secondary)]">LIMIT</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">{ord.quantity.toLocaleString()}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(ord.price, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(notional, 2)}</td>
                            <td className="py-2">
                              <span className="rounded bg-[rgba(0,230,118,0.1)] text-[#00E676] border border-[#00E676]/25 px-1.5 py-0.5 text-[8px] font-bold uppercase">
                                FILLED
                              </span>
                            </td>
                            <td className="py-2 text-center text-[var(--nq-text-muted)]">--</td>
                          </tr>
                        );
                      })
                    )
                  )}
                </tbody>
              </table>
            )}

            {/* Trade History Panel */}
            {activeTab === "history" && (
              <table className="w-full text-left font-mono">
                <thead>
                  <tr className="border-b border-[var(--nq-border)] text-[var(--nq-text-muted)] uppercase tracking-wider text-[8px]">
                    <th className="pb-1.5">Executed At</th>
                    <th className="pb-1.5">Symbol</th>
                    <th className="pb-1.5">Side</th>
                    <th className="pb-1.5 text-right">Qty</th>
                    <th className="pb-1.5 text-right">Price</th>
                    <th className="pb-1.5 text-right">Brokerage</th>
                    <th className="pb-1.5 text-right">STT</th>
                    <th className="pb-1.5 text-right">Net Value</th>
                    <th className="pb-1.5">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {tradingMode === "PAPER" ? (
                    finishedPaperTrades.length === 0 ? (
                      <tr>
                        <td colSpan={9} className="py-3">
                          <ListEmptyState
                            compact
                            title="No trade history yet"
                            description="Filled, cancelled, and rejected paper orders will appear here."
                          />
                        </td>
                      </tr>
                    ) : (
                      finishedPaperTrades.map((ord) => {
                        const statusColors: Record<string, string> = {
                          FILLED: "bg-[rgba(0,230,118,0.1)] text-[#00E676] border-[#00E676]/20",
                          CANCELLED: "bg-[rgba(158,158,158,0.1)] text-[#9E9E9E] border-[#9E9E9E]/20",
                          REJECTED: "bg-[rgba(255,59,92,0.1)] text-[#FF3B5C] border-[#FF3B5C]/20",
                        };
                        return (
                          <tr key={ord.id} className="border-b border-[rgba(255,255,255,0.03)] hover:bg-[rgba(255,255,255,0.015)] transition-colors">
                            <td className="py-2 text-[var(--nq-text-secondary)]">{new Date(ord.timestamp).toLocaleString()}</td>
                            <td className="py-2 font-bold text-[var(--nq-text-primary)]">{ord.symbol}</td>
                            <td className={`py-2 font-bold ${ord.side === "BUY" ? "text-[#00E676]" : "text-[#FF3B5C]"}`}>{ord.side}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">{ord.quantity.toLocaleString()}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(ord.price, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(ord.brokerage, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-secondary)]">₹{safeFormat(ord.stt, 2)}</td>
                            <td className="py-2 text-right text-[var(--nq-text-primary)] font-bold">₹{safeFormat(ord.net_amount, 2)}</td>
                            <td className="py-2">
                              <span className={`rounded px-1.5 py-0.5 text-[8px] font-bold uppercase border ${statusColors[ord.status] || "border-transparent"}`}>
                                {ord.status}
                              </span>
                            </td>
                          </tr>
                        );
                      })
                    )
                  ) : (
                    <tr>
                      <td colSpan={9} className="py-6 text-center text-[var(--nq-text-muted)] italic">
                        Live execution logs are rendered in the right-side Audit Log console.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            )}
          </>
        )}
      </div>
      <ConfirmDialog
        open={pendingCancel !== null}
        onOpenChange={(open) => {
          if (!open) setPendingCancel(null);
        }}
        title="Cancel pending order?"
        description={
          pendingCancel
            ? `This will cancel your pending limit order for ${pendingCancel.symbol}.`
            : undefined
        }
        confirmLabel="Cancel order"
        cancelLabel="Keep order"
        variant="destructive"
        onConfirm={() => {
          if (pendingCancel) {
            return executeCancelOrder(pendingCancel.orderId, pendingCancel.symbol);
          }
        }}
      />
      <ConfirmDialog
        open={confirmResetOpen}
        onOpenChange={setConfirmResetOpen}
        title="Reset paper trading wallet?"
        description="All open simulated positions will be closed and your paper balance reset to ₹1,00,000."
        confirmLabel="Reset wallet"
        cancelLabel="Keep positions"
        variant="destructive"
        onConfirm={executeResetWallet}
      />
    </div>
  );
}


