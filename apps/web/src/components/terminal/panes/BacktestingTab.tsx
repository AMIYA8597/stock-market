"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createLogger } from "@neuroquant/ui";
import { contractsApi } from "@/lib/contracts-api";

const log = createLogger("BacktestingTab");
import { safeFormat } from "@/lib/formatters";

const MAX_POLL_ATTEMPTS = 40;
const POLL_INTERVAL_MS = 1500;

interface BacktestStats {
  win_rate: number;
  total_trades: number;
  profit_factor: number;
  max_drawdown: number;
  sharpe_ratio: number;
}

interface BacktestingTabProps {
  symbol: string | undefined;
}

export default function BacktestingTab({ symbol }: BacktestingTabProps): JSX.Element {
  const [strategy, setStrategy] = useState<string>("macd_crossover");
  const [fastPeriod, setFastPeriod] = useState<number>(9);
  const [slowPeriod, setSlowPeriod] = useState<number>(21);
  const [backtestStats, setBacktestStats] = useState<BacktestStats | null>(null);
  const [backtestLoading, setBacktestLoading] = useState<boolean>(false);
  const [backtestError, setBacktestError] = useState<string | null>(null);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [timedOut, setTimedOut] = useState<boolean>(false);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef<boolean>(true);

  const clearPollTimer = useCallback(() => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearPollTimer();
    };
  }, [clearPollTimer]);

  const pollBacktestStatus = useCallback(
    (jobId: string, attempt = 0) => {
      clearPollTimer();
      pollTimerRef.current = setTimeout(async () => {
        if (!mountedRef.current) return;
        try {
          const statusRes = await contractsApi.getBacktestStatus(jobId);
          if (!mountedRef.current) return;
          if (
            statusRes.status === "COMPLETED" ||
            statusRes.status === "DONE" ||
            statusRes.status === "SUCCESS"
          ) {
            const results = await contractsApi.getBacktestResults(jobId);
            if (!mountedRef.current) return;
            setBacktestStats({
              win_rate: results.metrics.win_rate,
              total_trades: results.metrics.num_trades,
              profit_factor: results.metrics.profit_factor,
              max_drawdown: results.metrics.max_drawdown,
              sharpe_ratio: results.metrics.sharpe,
            });
            setBacktestLoading(false);
            setTimedOut(false);
            setBacktestError(null);
          } else if (statusRes.status === "FAILED") {
            setBacktestLoading(false);
            setBacktestStats(null);
            setTimedOut(false);
            setBacktestError(statusRes.error_message || "Backtest failed on backend.");
            log.error("Backtest failed on backend");
          } else if (attempt + 1 < MAX_POLL_ATTEMPTS) {
            pollBacktestStatus(jobId, attempt + 1);
          } else {
            setBacktestLoading(false);
            setTimedOut(true);
            setBacktestError("Backtest is still running and polling timed out.");
            log.error("Backtest polling timed out", { jobId });
          }
        } catch (e) {
          if (!mountedRef.current) return;
          log.error("Backtest status check failed", e);
          setBacktestLoading(false);
          setBacktestError(e instanceof Error ? e.message : "Failed to check backtest status.");
        }
      }, attempt === 0 ? 1000 : POLL_INTERVAL_MS);
    },
    [clearPollTimer],
  );

  const handleRunBacktest = async () => {
    if (!symbol) return;
    clearPollTimer();
    setBacktestLoading(true);
    setBacktestStats(null);
    setBacktestError(null);
    setTimedOut(false);
    setActiveJobId(null);
    try {
      const runRes = await contractsApi.runBacktest({
        symbol,
        strategy_name: strategy,
        parameters: { fast_period: fastPeriod, slow_period: slowPeriod },
      });
      if (!mountedRef.current) return;
      setActiveJobId(runRes.job_id);
      pollBacktestStatus(runRes.job_id, 0);
    } catch (e) {
      if (!mountedRef.current) return;
      log.error("Backtest request error", e);
      setBacktestLoading(false);
      setBacktestStats(null);
      setBacktestError(e instanceof Error ? e.message : "Backtest request failed.");
    }
  };

  const handleRetryPoll = () => {
    if (!activeJobId) return;
    setBacktestLoading(true);
    setTimedOut(false);
    setBacktestError(null);
    pollBacktestStatus(activeJobId, 0);
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 items-end">
        <div>
          <label className="block text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold mb-1">
            Strategy
          </label>
          <select
            value={strategy}
            onChange={(e) => setStrategy(e.target.value)}
            className="w-full rounded border border-[var(--nq-border)] bg-[var(--nq-bg-card)] px-2 py-3 md:py-1 min-h-[44px] md:min-h-0 text-[10px] text-[var(--nq-text-primary)] focus:outline-none focus:border-[var(--nq-accent-cyan)] font-mono"
          >
            <option value="macd_crossover">MACD Crossover</option>
            <option value="rsi_mean_reversion">RSI Mean Reversion</option>
            <option value="bollinger_breakout">Bollinger Breakout</option>
            <option value="ema_cross">EMA Cross (9/21)</option>
          </select>
        </div>
        <div>
          <label className="block text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold mb-1">
            Fast Period
          </label>
          <input
            type="number"
            value={fastPeriod}
            onChange={(e) => setFastPeriod(Number(e.target.value))}
            className="w-full rounded border border-[var(--nq-border)] bg-[var(--nq-bg-card)] px-2 py-3 md:py-1 min-h-[44px] md:min-h-0 text-[10px] text-[var(--nq-text-primary)] focus:outline-none focus:border-[var(--nq-accent-cyan)] font-mono"
            min={1}
            max={100}
          />
        </div>
        <div>
          <label className="block text-[8px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold mb-1">
            Slow Period
          </label>
          <input
            type="number"
            value={slowPeriod}
            onChange={(e) => setSlowPeriod(Number(e.target.value))}
            className="w-full rounded border border-[var(--nq-border)] bg-[var(--nq-bg-card)] px-2 py-3 md:py-1 min-h-[44px] md:min-h-0 text-[10px] text-[var(--nq-text-primary)] focus:outline-none focus:border-[var(--nq-accent-cyan)] font-mono"
            min={1}
            max={300}
          />
        </div>
        <div>
          <button
            type="button"
            onClick={handleRunBacktest}
            disabled={backtestLoading || !symbol}
            className="w-full rounded bg-[var(--nq-accent-cyan)] hover:bg-[rgba(0,212,245,0.8)] disabled:opacity-50 text-black font-semibold text-[10px] py-3 md:py-1 min-h-[44px] md:min-h-0 transition-colors"
          >
            {backtestLoading ? "Running..." : "Run Backtest"}
          </button>
        </div>
      </div>

      {backtestError ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[rgba(255,59,92,0.35)] bg-[rgba(255,59,92,0.08)] px-2.5 py-1.5 text-[10px] font-mono text-[#FF3B5C]">
          <span>{backtestError}</span>
          {timedOut && activeJobId ? (
            <button
              type="button"
              onClick={handleRetryPoll}
              className="rounded border border-[#FF3B5C]/50 px-2 py-0.5 text-[9px] font-bold uppercase hover:bg-[rgba(255,59,92,0.15)]"
            >
              Retry Status Check
            </button>
          ) : null}
        </div>
      ) : null}

      {backtestStats && (
        <div className="mt-1 rounded border border-[var(--nq-border)] glass-panel fade-in p-2">
          <p className="text-[9px] uppercase tracking-wider text-[var(--nq-text-muted)] font-semibold mb-1">
            Backtest Performance Results
          </p>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-5 font-mono text-[10px]">
            <div className="rounded glass-panel glow-hover p-1.5 border border-[var(--nq-border)]" style={{ animationDelay: '50ms' }}>
              <p className="text-[8px] text-[var(--nq-text-muted)] uppercase">Win Rate</p>
              <p className="text-xs font-bold text-[var(--nq-accent-green)]">
                {safeFormat(backtestStats.win_rate * 100, 1)}%
              </p>
            </div>
            <div className="rounded glass-panel glow-hover p-1.5 border border-[var(--nq-border)]" style={{ animationDelay: '100ms' }}>
              <p className="text-[8px] text-[var(--nq-text-muted)] uppercase">Total Trades</p>
              <p className="text-xs font-bold text-[var(--nq-text-primary)]">
                {backtestStats.total_trades}
              </p>
            </div>
            <div className="rounded glass-panel glow-hover p-1.5 border border-[var(--nq-border)]" style={{ animationDelay: '150ms' }}>
              <p className="text-[8px] text-[var(--nq-text-muted)] uppercase">Profit Factor</p>
              <p
                className={`text-xs font-bold ${
                  backtestStats.profit_factor >= 1 ? "text-[var(--nq-accent-green)]" : "text-[#FF3B5C]"
                }`}
              >
                {safeFormat(backtestStats.profit_factor, 2)}
              </p>
            </div>
            <div className="rounded glass-panel glow-hover p-1.5 border border-[var(--nq-border)]" style={{ animationDelay: '200ms' }}>
              <p className="text-[8px] text-[var(--nq-text-muted)] uppercase">Max Drawdown</p>
              <p className="text-xs font-bold text-[#FF3B5C]">
                {safeFormat(backtestStats.max_drawdown, 1)}%
              </p>
            </div>
            <div className="rounded glass-panel glow-hover p-1.5 border border-[var(--nq-border)] col-span-2 sm:col-span-1" style={{ animationDelay: '250ms' }}>
              <p className="text-[8px] text-[var(--nq-text-muted)] uppercase">Sharpe Ratio</p>
              <p className="text-xs font-bold text-[var(--nq-text-primary)]">
                {safeFormat(backtestStats.sharpe_ratio, 2)}
              </p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
