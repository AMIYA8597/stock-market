"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { motion } from "framer-motion";
import { BellRing, BrainCircuit, ShieldCheck, TrendingUp, Wallet } from "lucide-react";
import { createChart, ColorType, AreaSeries, LineSeries } from "lightweight-charts";
import type { IChartApi, ISeriesApi, Time } from "lightweight-charts";

import { Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle, Input, ListEmptyState, Modal, SkeletonDashboard, Table, TableCell, TableHead, TableRow } from "@neuroquant/ui";
import { Link } from "@/i18n/navigation";
import { alertsApi, paperTradingApi, portfolioApi } from "@/lib/api-client";
import { useSignalQuery } from "@/hooks/queries/useSignals";

type PaperPnl = {
  cash_balance?: number;
  daily_realized_loss?: number;
  realized_pnl?: number;
  total_equity?: number;
  unrealized_pnl?: number;
};

type PositionRow = {
  current_price?: number;
  market_value?: number;
  model_signal?: string;
  pnl?: number;
  quantity?: number;
  symbol: string;
};

function formatCurrency(value: number | null | undefined): string {
  const safeValue = Number.isFinite(value) ? Number(value) : 0;
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  }).format(safeValue);
}

function formatPercent(value: number | null | undefined): string {
  const safeValue = Number.isFinite(value) ? Number(value) : 0;
  return `${safeValue.toFixed(1)}%`;
}

function formatRatio(value: number | null | undefined): string {
  if (!Number.isFinite(value)) {
    return "--";
  }
  return Number(value).toFixed(2);
}

function getSignalBadgeVariant(direction: string | undefined): "bull" | "bear" | "sideways" {
  const normalized = (direction ?? "NEUTRAL").toUpperCase();
  if (normalized.includes("BUY")) {
    return "bull";
  }
  if (normalized.includes("SELL")) {
    return "bear";
  }
  return "sideways";
}


type PerformancePointView = { date: string; value: number; benchmark: number | null };

// One chart per mount; data updates in place, and the chart plus its resize
// listener are removed on unmount (the old inline ref leaked both and never
// redrew when the performance data changed).
function PerformanceChart({ series }: { series: PerformancePointView[] }) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const benchRef = useRef<ISeriesApi<"Line"> | null>(null);
  const portRef = useRef<ISeriesApi<"Area"> | null>(null);

  useEffect(() => {
    const node = containerRef.current;
    if (!node) return;
    const chart = createChart(node, {
      layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: 'rgba(255,255,255,0.45)' },
      grid: { vertLines: { color: 'rgba(255,255,255,0.08)' }, horzLines: { color: 'rgba(255,255,255,0.08)' } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: true },
    });
    chartRef.current = chart;
    benchRef.current = chart.addSeries(LineSeries, { color: '#8B9BB4', lineWidth: 2 });
    portRef.current = chart.addSeries(AreaSeries, {
      lineColor: '#00D4F5', topColor: 'rgba(0, 212, 245, 0.35)', bottomColor: 'rgba(0, 212, 245, 0.02)', lineWidth: 2,
    });
    const resize = () => { chart.applyOptions({ width: node.clientWidth }); };
    window.addEventListener('resize', resize);
    return () => {
      window.removeEventListener('resize', resize);
      chart.remove();
      chartRef.current = null;
      benchRef.current = null;
      portRef.current = null;
    };
  }, []);

  const dataKey = series.map((d) => `${d.date}:${d.value}:${d.benchmark}`).join('|');
  useEffect(() => {
    if (!chartRef.current || !benchRef.current || !portRef.current) return;
    // Use the real observation date as the time axis, not the array index.
    const toTime = (isoDate: string): Time => isoDate.slice(0, 10) as Time;
    // Days without a benchmark value are left out, never plotted as a placeholder.
    benchRef.current.setData(
      series
        .filter((d): d is PerformancePointView & { benchmark: number } => d.benchmark !== null)
        .map((d) => ({ time: toTime(d.date), value: d.benchmark }))
    );
    portRef.current.setData(series.map((d) => ({ time: toTime(d.date), value: d.value })));
    chartRef.current.timeScale().fitContent();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dataKey]);

  return <div className="h-[320px]" ref={containerRef} />;
}

export function DashboardOverview(): JSX.Element {
  const queryClient = useQueryClient();
  const [createAlertOpen, setCreateAlertOpen] = useState(false);
  const [alertSymbol, setAlertSymbol] = useState("NIFTY50");
  const [alertThreshold, setAlertThreshold] = useState("1.0");
  const [alertSubmitting, setAlertSubmitting] = useState(false);

  const handleCreateAlert = async () => {
    setAlertSubmitting(true);
    try {
      await alertsApi.create({
        name: `${alertSymbol} Price Alert`,
        symbol: alertSymbol,
        alert_type: "price",
        conditions: { threshold: parseFloat(alertThreshold) },
        channels: ["in_app"],
        cooldown_minutes: 15,
        is_active: true,
      });
      setCreateAlertOpen(false);
    } catch {
      // silently close — alerts page has full error handling
    } finally {
      setAlertSubmitting(false);
    }
  };

  const {
    data: pnl,
    isPending: isPendingPnl,
    isError: isErrorPnl,
  } = useQuery({
    queryKey: ["paper-trade", "pnl"],
    queryFn: () => paperTradingApi.getPnl() as Promise<PaperPnl>,
    retry: 1,
    staleTime: 30_000,
  });

  const {
    data: positions,
    isPending: isPendingPositions,
    isError: isErrorPositions,
  } = useQuery({
    queryKey: ["paper-trade", "positions"],
    queryFn: () => paperTradingApi.getPositions() as Promise<PositionRow[]>,
    retry: 1,
    staleTime: 30_000,
  });

  const {
    data: portfolios,
    isPending: isPendingPortfolios,
    isError: isErrorPortfolios,
  } = useQuery({
    queryKey: ["portfolios"],
    queryFn: () => portfolioApi.list(),
    retry: 1,
    staleTime: 30_000,
  });

  const portfolio = portfolios?.[0] ?? null;

  const {
    data: riskMetrics,
  } = useQuery({
    queryKey: ["risk", portfolio?.id],
    queryFn: () => portfolioApi.getRisk(portfolio!.id),
    enabled: Boolean(portfolio?.id),
    retry: 1,
  });

  const {
    data: performance,
  } = useQuery({
    queryKey: ["performance", portfolio?.id],
    queryFn: () => portfolioApi.getPerformance(),
    enabled: Boolean(portfolio?.id),
    retry: 1,
  });

  const {
    data: alertsHistory,
  } = useQuery({
    queryKey: ["alerts", "history"],
    queryFn: () => alertsApi.getHistory(6),
    retry: 1,
    staleTime: 30_000,
  });

  const {
    data: signal,
  } = useSignalQuery("NIFTY50");

  // Only block render while queries are actively fetching (not errored).
  // Errored queries resolve immediately so the dashboard never hangs forever.
  const isLoading =
    (isPendingPnl && !isErrorPnl) &&
    (isPendingPositions && !isErrorPositions) &&
    (isPendingPortfolios && !isErrorPortfolios);

  // Global blocking error removed to allow graceful degradation of individual widgets

  const modelBreakdown = useMemo(() => {
    if (!signal?.models) {
      return [];
    }

    const regimeProbs = signal.regime?.probs;

    return Object.entries(signal.models)
      .filter(([key]) => key !== "technical" && key !== "regime")
      .flatMap(([key, model]) => {
        if (typeof model !== "object" || model === null) {
          return [];
        }
        const record = model as Record<string, unknown>;
        let value: number | null = null;

        if (key === "hmm_garch") {
          const stateKey = String(record.regime_signal ?? signal.regime?.state ?? "").toLowerCase();
          if (
            regimeProbs &&
            (stateKey === "bull" || stateKey === "bear" || stateKey === "sideways" || stateKey === "crisis")
          ) {
            const prob = regimeProbs[stateKey];
            if (typeof prob === "number" && Number.isFinite(prob)) {
              value = prob;
            }
          }
          if (value === null && typeof record.vol_forecast_21d === "number" && Number.isFinite(record.vol_forecast_21d)) {
            value = record.vol_forecast_21d;
          } else if (value === null && typeof record.vol_forecast_1d === "number" && Number.isFinite(record.vol_forecast_1d)) {
            value = record.vol_forecast_1d;
          }
        } else if (typeof record.xgb_confidence === "number" && Number.isFinite(record.xgb_confidence)) {
          value = record.xgb_confidence;
        } else if (typeof record.raw_signal === "number" && Number.isFinite(record.raw_signal)) {
          value = record.raw_signal;
        } else if (typeof record.spillover_risk === "number" && Number.isFinite(record.spillover_risk)) {
          value = record.spillover_risk;
        } else if (typeof record.pattern_score === "number" && Number.isFinite(record.pattern_score)) {
          value = record.pattern_score;
        } else if (typeof record.momentum_score === "number" && Number.isFinite(record.momentum_score)) {
          value = record.momentum_score;
        }

        if (value === null) {
          return [];
        }

        return [
          {
            label: key,
            confidence: value * 100, // convert to percentage scale
          },
        ];
      });
  }, [signal?.models, signal?.regime?.probs, signal?.regime?.state]);

  if (isLoading) {
    return <SkeletonDashboard statCount={4} withChart withTable label="Loading dashboard data" />;
  }

  const pnlData = pnl ?? {};
  const openPositions = positions ?? [];
  const alerts = alertsHistory ?? [];
  const performanceSeries = Array.isArray(performance?.series)
    ? performance.series.map((point) => ({
        date: point.date,
        day: new Date(point.date).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
        value: Number(point.portfolio_value ?? 0),
        benchmark: point.benchmark_value,
      }))
    : [];

  const kpis = [
    {
      label: "Total Equity",
      value: formatCurrency(pnlData.total_equity),
      detail: `Cash ${formatCurrency(pnlData.cash_balance)}`,
      icon: Wallet,
    },
    {
      label: "Unrealized P&L",
      value: formatCurrency(pnlData.unrealized_pnl),
      detail: Number(pnlData.unrealized_pnl ?? 0) >= 0 ? "Open profit" : "Open loss",
      icon: TrendingUp,
    },
    {
      label: "Realized P&L",
      value: formatCurrency(pnlData.realized_pnl),
      detail: `Daily loss ${formatCurrency(pnlData.daily_realized_loss)}`,
      icon: ShieldCheck,
    },
    {
      label: "Signal Bias",
      value: signal?.ensemble?.signal ?? "NEUTRAL",
      detail: `${Math.round((signal?.ensemble?.confidence ?? 0) * 100)}% confidence`,
      icon: BrainCircuit,
    },
  ];

  const regimeProbabilities = signal?.regime?.probs as
    | Partial<Record<"bull" | "bear" | "sideways" | "crisis", number>>
    | undefined;
  const regimeCards = [
    { label: "Bull", value: Number(regimeProbabilities?.bull ?? 0), color: "#00E676" },
    { label: "Bear", value: Number(regimeProbabilities?.bear ?? 0), color: "#FF5B5C" },
    { label: "Sideways", value: Number(regimeProbabilities?.sideways ?? 0), color: "#F7C948" },
    { label: "Crisis", value: Number(regimeProbabilities?.crisis ?? 0), color: "#DC2626" },
  ];

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 pb-8"
    >
      <div className="rounded-[1.4rem] border border-white/10 bg-[linear-gradient(135deg,rgba(0,212,245,0.12),rgba(255,255,255,0.03))] px-6 py-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-2">
            <Badge variant="outline" className="border-white/10 bg-white/[0.06] text-[10px] uppercase tracking-[0.16em] text-[var(--nq-text-secondary)]">
              Desk Overview
            </Badge>
            <h1 className="text-3xl font-semibold tracking-tight text-[var(--nq-text-primary)] sm:text-4xl">
              Market Dashboard & Portfolio Overview
            </h1>
            <p className="max-w-3xl text-sm leading-7 text-[var(--nq-text-secondary)]">
              Monitor your live portfolio, track market movements, and analyze AI-driven model signals in real-time.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => setCreateAlertOpen(true)}>Create alert</Button>
            <Button
              variant="secondary"
              onClick={() => {
                void queryClient.invalidateQueries({ queryKey: ["paper-trade"] });
                void queryClient.invalidateQueries({ queryKey: ["portfolios"] });
                void queryClient.invalidateQueries({ queryKey: ["risk"] });
                void queryClient.invalidateQueries({ queryKey: ["performance"] });
                void queryClient.invalidateQueries({ queryKey: ["alerts"] });
                void queryClient.invalidateQueries({ queryKey: ["signal"] });
              }}
            >
              Refresh desk
            </Button>
          </div>
        </div>
      </div>

      <section className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        {kpis.map((item) => {
          const Icon = item.icon;
          return (
            <Card key={item.label}>
              <CardHeader>
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <CardDescription>{item.label}</CardDescription>
                    <CardTitle className="mt-2 text-2xl">{item.value}</CardTitle>
                  </div>
                  <div className="rounded-2xl border border-white/10 bg-white/5 p-3 text-[var(--nq-accent)]">
                    <Icon className="h-5 w-5" />
                  </div>
                </div>
              </CardHeader>
              <CardContent>
                <p className="text-sm text-[var(--nq-text-secondary)]">{item.detail}</p>
              </CardContent>
            </Card>
          );
        })}
      </section>

      <section className="grid gap-6 xl:grid-cols-[1.45fr_0.95fr]">
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-4">
              <div>
                <CardTitle>Equity Curve</CardTitle>
                <CardDescription>
                  {performance && !performance.benchmark_available
                    ? "Current holdings revalued over recent sessions. Benchmark (NIFTY 50) data unavailable — not shown."
                    : "Current holdings revalued over recent sessions vs NIFTY 50."}
                </CardDescription>
              </div>
              <div className="flex items-center gap-2">
                {performance && !performance.benchmark_available ? (
                  <Badge variant="warning">Benchmark unavailable</Badge>
                ) : null}
                <Badge variant="secondary">{performanceSeries.length} points</Badge>
              </div>
            </div>
          </CardHeader>
          <CardContent>
            <div className="h-[320px]">
              <PerformanceChart series={performanceSeries} />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-4">
              <div>
                <CardTitle>Market Regime</CardTitle>
                <CardDescription>Model probabilities from the current signal snapshot.</CardDescription>
              </div>
              <Badge variant={getSignalBadgeVariant(signal?.ensemble?.signal)} data-testid="dashboard-signal-badge">
                {signal?.ensemble?.signal ?? "NEUTRAL"}
              </Badge>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            {regimeCards.map((item) => (
              <div key={item.label} className="space-y-2">
                <div className="flex items-center justify-between text-sm">
                  <span className="text-[var(--nq-text-secondary)]">{item.label}</span>
                  <span className="font-medium text-[var(--nq-text-primary)]">{formatPercent(item.value * 100)}</span>
                </div>
                <div className="h-2 rounded-full bg-white/[0.08]">
                  <div className="h-2 rounded-full" style={{ width: `${Math.max(0, Math.min(100, item.value * 100))}%`, backgroundColor: item.color }} />
                </div>
              </div>
            ))}

            <div className="rounded-[1.2rem] border border-white/10 bg-white/[0.04] p-4">
              <p className="text-xs uppercase tracking-[0.14em] text-[var(--nq-text-secondary)]">Model Confidence</p>
              <div className="mt-4 space-y-3">
                {modelBreakdown.length === 0 ? (
                  <p className="text-sm text-[var(--nq-text-secondary)]">No model breakdown available.</p>
                ) : (
                  modelBreakdown.map((item) => (
                    <div key={item.label} className="space-y-2">
                      <div className="flex items-center justify-between text-sm">
                        <span className="text-[var(--nq-text-secondary)]">{item.label}</span>
                        <span className="font-medium text-[var(--nq-text-primary)]">{formatPercent(item.confidence)}</span>
                      </div>
                      <div className="h-2 rounded-full bg-white/[0.08]">
                        <div className="h-2 rounded-full bg-[linear-gradient(90deg,var(--nq-accent),#69f5ff)]" style={{ width: `${Math.max(0, Math.min(100, item.confidence))}%` }} />
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 sm:gap-3">
              <div className="min-w-0 rounded-2xl border border-white/10 bg-white/5 p-3 text-center">
                <p className="text-[10px] uppercase tracking-[0.14em] text-[var(--nq-text-secondary)]">Sharpe</p>
                <p className="mt-1 font-mono text-base font-semibold tabular-nums text-[var(--nq-text-primary)] sm:text-lg">{formatRatio(riskMetrics?.sharpe_ratio ?? null)}</p>
              </div>
              <div className="min-w-0 rounded-2xl border border-white/10 bg-white/5 p-3 text-center">
                <p className="text-[10px] uppercase tracking-[0.14em] text-[var(--nq-text-secondary)]">Sortino</p>
                <p className="mt-1 font-mono text-base font-semibold tabular-nums text-[var(--nq-text-primary)] sm:text-lg">{formatRatio(riskMetrics?.sortino_ratio ?? null)}</p>
              </div>
              <div className="min-w-0 rounded-2xl border border-white/10 bg-white/5 p-3 text-center">
                <p className="text-[10px] uppercase tracking-[0.14em] text-[var(--nq-text-secondary)]">Beta</p>
                <p className="mt-1 font-mono text-base font-semibold tabular-nums text-[var(--nq-text-primary)] sm:text-lg">{formatRatio(riskMetrics?.beta ?? null)}</p>
              </div>
            </div>
          </CardContent>
        </Card>
      </section>

      <section className="grid gap-6 xl:grid-cols-[1.2fr_0.8fr]">
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-4">
              <div>
                <CardTitle>Open Positions</CardTitle>
                <CardDescription>Lean table view that stays stable even when some backend fields are missing.</CardDescription>
              </div>
              <Badge variant="outline" className="border-white/10 bg-white/[0.06] text-[var(--nq-text-secondary)]">
                {openPositions.length} active
              </Badge>
            </div>
          </CardHeader>
          <CardContent className="overflow-x-auto">
            <Table>
              <thead>
                <TableRow>
                  <TableHead>Symbol</TableHead>
                  <TableHead>Qty</TableHead>
                  <TableHead>Price</TableHead>
                  <TableHead>P&amp;L</TableHead>
                  <TableHead>Signal</TableHead>
                </TableRow>
              </thead>
              <tbody>
                {openPositions.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={5} className="p-4">
                      <ListEmptyState
                        compact
                        title="No open positions yet"
                        description="Open the Terminal to explore signals and place your first paper trade."
                        action={
                          <Link
                            href="/terminal"
                            className="inline-flex h-8 items-center justify-center rounded-[var(--ds-radius-lg)] bg-[var(--ds-color-primary-400)] px-3 text-xs font-semibold text-[var(--ds-text-invert)] transition-colors duration-150 hover:bg-[var(--ds-color-primary-300)]"
                          >
                            Open Terminal
                          </Link>
                        }
                      />
                    </TableCell>
                  </TableRow>
                ) : (
                  openPositions.map((row) => (
                    <TableRow key={row.symbol}>
                      <TableCell className="font-semibold">{row.symbol}</TableCell>
                      <TableCell>{row.quantity ?? 0}</TableCell>
                      <TableCell>{formatCurrency(row.current_price)}</TableCell>
                      <TableCell className={(row.pnl ?? 0) >= 0 ? "text-[var(--nq-bull)]" : "text-[var(--nq-bear)]"}>
                        {formatCurrency(row.pnl)}
                      </TableCell>
                      <TableCell>{row.model_signal ?? signal?.ensemble?.signal ?? "NEUTRAL"}</TableCell>
                    </TableRow>
                  ))
                )}
              </tbody>
            </Table>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-4">
              <div>
                <CardTitle>Recent Alerts</CardTitle>
                <CardDescription>Latest system activity from the alert stream.</CardDescription>
              </div>
              <BellRing className="h-5 w-5 text-[var(--nq-accent)]" />
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {alerts.length === 0 ? (
              <ListEmptyState
                icon={<BellRing className="h-5 w-5" />}
                compact
                title="No alerts have fired yet"
                description="Create custom price or signal alerts to monitor opportunities automatically."
                action={
                  <Link
                    href="/alerts"
                    className="inline-flex h-8 items-center justify-center rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-3 text-xs font-semibold text-[var(--ds-text-primary)] transition-colors duration-150 hover:bg-[var(--ds-surface-3)]"
                  >
                    Create alert
                  </Link>
                }
              />
            ) : (
              alerts.map((item) => (
                <div key={item.id} className="rounded-[1.1rem] border border-white/10 bg-white/5 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <p className="font-medium text-[var(--nq-text-primary)]">{item.alert_name}</p>
                      <p className="mt-1 text-sm text-[var(--nq-text-secondary)]">{item.message}</p>
                    </div>
                    <Badge variant="secondary">{item.symbol}</Badge>
                  </div>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </section>

      <Modal
        open={createAlertOpen}
        onOpenChange={setCreateAlertOpen}
        title="Create alert"
        description="Configure a new real-time alert for price or signal changes."
      >
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <Input value={alertSymbol} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setAlertSymbol(e.target.value)} placeholder="Symbol" />
            <Input value={alertThreshold} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setAlertThreshold(e.target.value)} placeholder="Threshold %" />
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setCreateAlertOpen(false)}>
              Cancel
            </Button>
            <Button type="button" onClick={handleCreateAlert} disabled={alertSubmitting}>
              {alertSubmitting ? "Creating..." : "Create Alert"}
            </Button>
          </div>
        </div>
      </Modal>
    </motion.div>
  );
}
