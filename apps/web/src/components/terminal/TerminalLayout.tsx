/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unused-vars, prefer-const, react-hooks/exhaustive-deps, react/no-unescaped-entities, react/display-name */
"use client";

import { useState, useEffect, useRef, type ReactNode } from "react";
import { Panel, Group, Separator } from "react-resizable-panels";
import { cn } from "@/lib/utils";

interface TerminalLayoutProps {
  topBar: ReactNode;
  watchlist: ReactNode;
  chartSection: ReactNode;
  signalPanel: ReactNode;
  paperTradePanel?: ReactNode;
  alertsPanel?: ReactNode;
  statusBanner?: ReactNode;
  overlay?: ReactNode;
  selectedSymbol?: string;
  className?: string;
}

type MobileTab = "watchlist" | "chart" | "signal" | "orders" | "alerts";
type RightTab = "signal" | "orders" | "alerts";

const MOBILE_TABS: Array<{ id: MobileTab; label: string }> = [
  { id: "watchlist", label: "Watchlist" },
  { id: "chart", label: "Chart" },
  { id: "signal", label: "Signal" },
  { id: "orders", label: "Orders" },
  { id: "alerts", label: "Alerts" },
];

const RIGHT_TABS: Array<{ id: RightTab; label: string }> = [
  { id: "signal", label: "AI Signal" },
  { id: "orders", label: "Orders / Paper" },
  { id: "alerts", label: "Alerts" },
];

export default function TerminalLayout({
  topBar,
  watchlist,
  chartSection,
  signalPanel,
  paperTradePanel,
  alertsPanel,
  statusBanner,
  overlay,
  selectedSymbol,
  className,
}: TerminalLayoutProps): JSX.Element {
  const [activeTab, setActiveTab] = useState<MobileTab>("watchlist");
  const withBanner = Boolean(statusBanner);
  const rowClass = withBanner ? "grid-rows-terminal-with-banner" : "grid-rows-terminal";
  const contentRowClass = withBanner ? "row-start-3" : "row-start-2";

  // Watch for symbol selection from watchlist to auto-switch tab to chart on mobile/tablet
  const lastSymbolRef = useRef(selectedSymbol);
  useEffect(() => {
    if (selectedSymbol && selectedSymbol !== lastSymbolRef.current) {
      setActiveTab("chart");
      lastSymbolRef.current = selectedSymbol;
    }
  }, [selectedSymbol]);

  const [mounted, setMounted] = useState(false);
  const [isDesktop, setIsDesktop] = useState(true);

  useEffect(() => {
    setMounted(true);
    // Must match the "terminal" breakpoint in tailwind.config.ts (1280px)
    const media = window.matchMedia("(min-width: 1280px)");
    setIsDesktop(media.matches);
    const listener = () => setIsDesktop(media.matches);
    media.addEventListener("change", listener);
    return () => media.removeEventListener("change", listener);
  }, []);

  const [rightActiveTab, setRightActiveTab] = useState<RightTab>("signal");

  // Prevent hydration mismatch by rendering a structural skeleton until mounted
  if (!mounted) {
    return (
      <main className={cn("terminal-root relative", className)}>
        <div className={cn("terminal-grid nq-premium-bg nq-grid-overlay terminal:min-w-terminal", rowClass)}>
          <div className="terminal-topbar">{topBar}</div>
          <div className={cn("col-span-3 flex h-full min-h-0 w-full items-center justify-center overflow-hidden", contentRowClass)}>
            <div aria-hidden="true" className="nq-shimmer h-full w-full bg-[var(--bg-surface)]" />
          </div>
        </div>
      </main>
    );
  }

  return (
    <main className={cn("terminal-root relative", className)}>
      <div
        className={cn(
          "terminal-grid nq-premium-bg nq-grid-overlay terminal:min-w-terminal",
          rowClass,
        )}
      >
        <div className="terminal-topbar">
          {topBar}
        </div>

        {withBanner ? (
          <div className="col-span-3 row-start-2 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-layout-gutter py-2 text-xs text-[var(--text-secondary)]">
            {statusBanner}
          </div>
        ) : null}

        {/* Mobile & Tablet Tab Bar — matches 1280px terminal breakpoint so 1024-1279px viewports stay navigable */}
        <div
          role="tablist"
          aria-label="Terminal panels"
          className="col-span-3 flex shrink-0 overflow-x-auto border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-xs font-semibold uppercase tracking-wider terminal:hidden"
        >
          {MOBILE_TABS.map((tab) => {
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                onClick={() => setActiveTab(tab.id)}
                className={cn(
                  "flex-1 whitespace-nowrap border-b-2 px-3 py-3 text-center transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ds-color-primary-300)]",
                  isActive
                    ? "border-[var(--accent-cyan)] text-[var(--text-primary)]"
                    : "border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                )}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        {isDesktop ? (
          <div className={cn("col-span-3 h-full min-h-0 w-full overflow-hidden", contentRowClass)}>
            <Group orientation="horizontal">
              <Panel defaultSize={20} minSize={15} className="terminal-pane--left border-r border-[var(--border-subtle)] bg-[var(--bg-surface)]">
                {watchlist}
              </Panel>
              <Separator className="w-1.5 transition-colors duration-150 hover:bg-[var(--accent-cyan)] data-[resize-handle-state=drag]:bg-[var(--accent-cyan)]" />
              <Panel defaultSize={55} minSize={30} className="terminal-pane--center border-r border-[var(--border-subtle)] bg-[var(--bg-base)]">
                {chartSection}
              </Panel>
              <Separator className="w-1.5 transition-colors duration-150 hover:bg-[var(--accent-cyan)] data-[resize-handle-state=drag]:bg-[var(--accent-cyan)]" />
              <Panel defaultSize={25} minSize={20} className="terminal-pane--right flex h-full flex-col overflow-hidden bg-[var(--bg-surface)]">
                <div
                  role="tablist"
                  aria-label="Signal and order panels"
                  className="flex shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-base)] px-2"
                >
                  {RIGHT_TABS.map((tab) => {
                    const isActive = rightActiveTab === tab.id;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={isActive}
                        onClick={() => setRightActiveTab(tab.id)}
                        className={cn(
                          "border-b-2 px-3 py-2 text-[10px] font-semibold uppercase tracking-wider transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ds-color-primary-300)]",
                          isActive
                            ? "border-[var(--accent-cyan)] text-[var(--text-primary)]"
                            : "border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                        )}
                      >
                        {tab.label}
                      </button>
                    );
                  })}
                </div>
                <div className="flex-1 min-h-0 overflow-hidden">
                  <div className={cn("h-full w-full", rightActiveTab === "signal" ? "block" : "hidden")}>
                    {signalPanel}
                  </div>
                  <div className={cn("h-full w-full", rightActiveTab === "orders" ? "block" : "hidden")}>
                    {paperTradePanel}
                  </div>
                  <div className={cn("h-full w-full", rightActiveTab === "alerts" ? "block" : "hidden")}>
                    {alertsPanel}
                  </div>
                </div>
              </Panel>
            </Group>
          </div>
        ) : (
          <>
            <aside className={cn("terminal-pane terminal-pane--left h-full w-full", activeTab === "watchlist" ? "block" : "hidden", contentRowClass)}>
              {watchlist}
            </aside>
            <section className={cn("terminal-pane terminal-pane--center h-full w-full", activeTab === "chart" ? "block" : "hidden", contentRowClass)}>
              {chartSection}
            </section>
            <aside className={cn("terminal-pane terminal-pane--right h-full w-full", activeTab === "signal" ? "block" : "hidden", contentRowClass)}>
              {signalPanel}
            </aside>
            <aside className={cn("terminal-pane terminal-pane--orders h-full w-full", activeTab === "orders" ? "block" : "hidden", contentRowClass)}>
              {paperTradePanel}
            </aside>
            <aside className={cn("terminal-pane terminal-pane--alerts h-full w-full", activeTab === "alerts" ? "block" : "hidden", contentRowClass)}>
              {alertsPanel}
            </aside>
          </>
        )}
      </div>

      {overlay ? (
        <div className="pointer-events-none absolute inset-0">
          {overlay}
        </div>
      ) : null}
    </main>
  );
}
