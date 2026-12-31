/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unused-vars, prefer-const, react-hooks/exhaustive-deps, react/no-unescaped-entities, react/display-name */
"use client";

import { useEffect, useState } from "react";
import { Brain, TrendingUp, AlertTriangle } from "lucide-react";
import { Card, CardHeader, CardTitle, Badge, Button, DashboardEmptyState, PaginationControls, SkeletonCard, createLogger } from "@neuroquant/ui";

const log = createLogger("SignalsFeedPage");
import { useSignalFeed } from "@/hooks/useSignalFeed";
import { marketApi } from "@/lib/api-client";
import { Link } from "@/i18n/navigation";
import { cn } from "@neuroquant/ui";

export function SignalsFeedPage() {
  const [symbols, setSymbols] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(12);

  // Subscribe to signals for the loaded symbols
  const { signals, status } = useSignalFeed(symbols);

  useEffect(() => {
    async function loadUniverse() {
      try {
        const universe = await marketApi.getUniverse();
        // Subscribe to top 50 symbols for the feed
        const toSubscribe = universe.instruments.map((s: { symbol: string }) => s.symbol).slice(0, 50);
        setSymbols(toSubscribe);
      } catch (err) {
        log.error("Failed to load universe", err);
        setSymbols([]);
      } finally {
        setLoading(false);
      }
    }
    void loadUniverse();
  }, []);

  const signalList = Array.from(signals.values()).sort((a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime());
  const paginatedSignals = signalList.slice((page - 1) * pageSize, page * pageSize);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="font-display text-xl font-bold text-nq-text-primary">Live AI Signals</h1>
          <p className="text-sm text-nq-text-secondary mt-1">Real-time signal feed across the universe.</p>
        </div>
        <Badge variant={status === "connected" ? "bull" : status === "reconnecting" ? "warning" : "default"}>
          {status === "connected" ? "Live" : status === "reconnecting" ? "Reconnecting..." : "Disconnected"}
        </Badge>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
        {loading ? (
          Array.from({ length: 8 }, (_, idx) => (
            <SkeletonCard key={`sig-skel-${idx}`} lines={3} />
          ))
        ) : signalList.length === 0 ? (
          <div className="col-span-full">
            <DashboardEmptyState
              icon={<Brain className="h-6 w-6" />}
              title="Waiting for live signals"
              description="Live AI signals stream in as models evaluate symbols. Explore Markets or open the Terminal while waiting."
              action={
                <Link
                  href="/markets"
                  className="inline-flex h-8 items-center justify-center rounded-[var(--ds-radius-lg)] bg-[var(--ds-color-primary-400)] px-3 text-xs font-semibold text-[var(--ds-text-invert)] transition-colors duration-150 hover:bg-[var(--ds-color-primary-300)]"
                >
                  Open Markets
                </Link>
              }
              secondaryAction={
                <Link
                  href="/terminal"
                  className="inline-flex h-8 items-center justify-center rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-3 text-xs font-semibold text-[var(--ds-text-primary)] transition-colors duration-150 hover:bg-[var(--ds-surface-3)]"
                >
                  Open Terminal
                </Link>
              }
            />
          </div>
        ) : (
          paginatedSignals.map((sig) => (
            <Card key={sig.symbol} className="hover:border-nq-accent/50 transition-colors">
              <CardHeader className="pb-3 flex flex-row items-start justify-between">
                <div>
                  <Link href={`/markets/stocks/${sig.symbol}`} className="font-mono font-bold text-lg text-nq-text-primary hover:text-nq-accent">
                    {sig.symbol}
                  </Link>
                  <p className="text-[10px] text-nq-text-tertiary mt-1">
                    {new Date(sig.timestamp).toLocaleTimeString()}
                  </p>
                </div>
                <Badge variant={sig.direction.includes("BUY") ? "bull" : sig.direction.includes("SELL") ? "bear" : "default"}>
                  {sig.direction.replace("_", " ")}
                </Badge>
              </CardHeader>
              <div className="px-4 pb-4">
                <div className="flex items-center justify-between">
                  <span className="text-xs text-nq-text-secondary">AI Confidence</span>
                  <span className="font-mono text-sm text-nq-text-primary">
                    {(Math.max(0, Math.min(1, sig.confidence)) * 100).toFixed(1)}%
                  </span>
                </div>
                <div className="w-full h-1.5 rounded-full bg-nq-bg-elevated mt-2 overflow-hidden">
                  <div 
                    className={cn(
                      "h-full rounded-full transition-all",
                      sig.direction.includes("BUY") ? "bg-nq-bull" : sig.direction.includes("SELL") ? "bg-nq-bear" : "bg-nq-text-secondary"
                    )}
                    style={{ width: `${Math.max(0, Math.min(100, sig.confidence * 100))}%` }}
                  />
                </div>
              </div>
            </Card>
          ))
        )}
      </div>

      {!loading && signalList.length > 0 ? (
        <PaginationControls
          page={page}
          pageSize={pageSize}
          pageSizeOptions={[12, 24, 48]}
          totalItems={signalList.length}
          currentItemCount={paginatedSignals.length}
          itemLabel="signals"
          onPageChange={setPage}
          onPageSizeChange={(nextSize) => {
            setPageSize(nextSize);
            setPage(1);
          }}
          className="rounded-lg border border-nq-border bg-nq-bg-card"
        />
      ) : null}
    </div>
  );
}
