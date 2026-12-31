"use client";

import dynamic from "next/dynamic";
import { Skeleton, SkeletonCard, SkeletonChart, SkeletonList } from "@neuroquant/ui";
import TopBar from "@/components/terminal/TopBar";
import Watchlist from "@/components/terminal/Watchlist";
import TerminalLayout from "@/components/terminal/TerminalLayout";

const ChartSection = dynamic(() => import("@/components/terminal/ChartSection"), {
  ssr: false,
  loading: () => (
    <div className="h-full w-full p-3">
      <SkeletonChart height="100%" bars={16} label="Loading chart panel" className="h-full" />
    </div>
  ),
});
const SignalPanel = dynamic(() => import("@/components/terminal/SignalPanel"), {
  ssr: false,
  loading: () => (
    <div role="status" aria-label="Loading signal panel" className="space-y-3 p-3">
      <SkeletonCard lines={3} />
      <SkeletonList rows={4} withTrailing label="Loading model signals" />
    </div>
  ),
});
const PaperTradePanel = dynamic(() => import("@/components/terminal/panes/PaperTradePanel"), {
  ssr: false,
  loading: () => (
    <div role="status" aria-label="Loading paper trade panel" className="space-y-3 p-3">
      <Skeleton className="h-9 w-full" />
      <SkeletonCard lines={4} />
    </div>
  ),
});
const AlertsManager = dynamic(() => import("@/components/terminal/panes/AlertsManager"), {
  ssr: false,
  loading: () => (
    <div role="status" aria-label="Loading alerts panel" className="p-3">
      <SkeletonList rows={4} withTrailing={false} label="Loading alerts" />
    </div>
  ),
});

import { useTerminalData } from "@/hooks/useTerminalData";
import { AuthGuard } from "@/components/auth/AuthGuard";

export default function RootPage(): JSX.Element {
  const { selectedSignal, selectedSymbol, watchlistSignals, wlLists, loading, refreshing, signalStreamStatus, error, setSelectedSymbol, addWatchlistSymbol, removeWatchlistSymbol } = useTerminalData();

  return (
    <AuthGuard>
      <TerminalLayout
        selectedSymbol={selectedSymbol}
        topBar={<TopBar selectedSignal={selectedSignal} refreshing={refreshing} signalStreamStatus={signalStreamStatus} />}
        statusBanner={
          <div className="flex w-full items-center justify-between font-mono text-[10px] leading-normal tracking-wide">
            <span className="text-[var(--nq-accent-cyan)]">
              {/* No validation result (CPCV or otherwise) is published by the API yet,
                  so make no validation claim here. */}
              <strong>Research preview · paper trading only:</strong> Signals are model outputs on delayed market data. Model validation results are not published yet. Not investment advice.
            </span>
            {error && (
              <span className="ml-4 font-bold text-[#FF3B5C]">
                Feed error: {error}
              </span>
            )}
          </div>
        }
        watchlist={<Watchlist signals={watchlistSignals} wlLists={wlLists} selectedSymbol={selectedSymbol} onSelectSymbol={setSelectedSymbol} onAddSymbol={addWatchlistSymbol} onRemoveSymbol={removeWatchlistSymbol} />}
        chartSection={<ChartSection signal={selectedSignal} onSelectSymbol={setSelectedSymbol} defaultSymbol={selectedSymbol} />}
        signalPanel={<SignalPanel signal={selectedSignal} selectedSymbol={selectedSymbol} />}
        paperTradePanel={<PaperTradePanel selectedSymbol={selectedSymbol} />}
        alertsPanel={<AlertsManager />}
        overlay={
          loading && watchlistSignals.length === 0 ? (
            <div
              role="status"
              aria-label="Loading terminal feed"
              className="grid h-full w-full grid-cols-1 gap-4 bg-[var(--bg-base)]/80 p-4 backdrop-blur-[1px] terminal:grid-cols-[var(--terminal-sidebar-width)_minmax(0,1fr)_var(--terminal-signal-width)]"
            >
              <div className="hidden terminal:block">
                <SkeletonList rows={8} withTrailing label="Loading watchlist" />
              </div>
              <SkeletonChart height="100%" bars={16} label="Loading terminal chart" className="h-full" />
              <div className="hidden space-y-3 terminal:block">
                <SkeletonCard lines={3} />
                <SkeletonList rows={4} withTrailing label="Loading signals" />
              </div>
            </div>
          ) : undefined
        }
      />
    </AuthGuard>
  );
}
