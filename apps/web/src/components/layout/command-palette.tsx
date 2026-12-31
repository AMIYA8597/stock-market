"use client";

import { useEffect, useState, useCallback, useRef, useMemo } from "react";
import { useRouter } from "@/i18n/navigation";
import {
  Search,
  TrendingUp,
  Bitcoin,
  BarChart3,
  ArrowRight,
  Loader2,
  AlertCircle,
} from "lucide-react";
import { cn, SearchEmptyState, useDebounce } from "@neuroquant/ui";
import { useUIStore } from "@/stores/ui-store";
import { marketApi } from "@/lib/api-client";

interface SearchItem {
  symbol: string;
  name: string;
  type: "stock" | "crypto" | "etf" | "index" | "page";
  route?: string;
  exchange?: string;
}

function getMarketRoute(item: SearchItem): string {
  if (item.type === "crypto") {
    return `/markets/crypto/${encodeURIComponent(item.symbol)}`;
  }
  return `/markets/stocks/${encodeURIComponent(item.symbol)}`;
}

const typeIcons: Record<string, typeof TrendingUp> = {
  stock: TrendingUp,
  crypto: Bitcoin,
  etf: BarChart3,
  index: BarChart3,
  page: ArrowRight,
};

const PAGE_SHORTCUTS: SearchItem[] = [
  { symbol: "TERMINAL", name: "Open Terminal", type: "page", route: "/terminal" },
  { symbol: "DASHBOARD", name: "Open Dashboard", type: "page", route: "/dashboard" },
  { symbol: "MARKETS", name: "Open Markets", type: "page", route: "/markets" },
  { symbol: "SIGNALS", name: "Open Signals Feed", type: "page", route: "/signals" },
  { symbol: "SCREENER", name: "Open Screener", type: "page", route: "/screener" },
  { symbol: "RESEARCH", name: "Open Research", type: "page", route: "/research" },
  { symbol: "BACKTEST", name: "Open Backtest Lab", type: "page", route: "/backtest-lab" },
  { symbol: "PORTFOLIO", name: "Open Portfolio", type: "page", route: "/portfolio" },
  { symbol: "ORDERS", name: "Open Order History", type: "page", route: "/portfolio/orders" },
  { symbol: "FUNDS", name: "Open Wallet & Funds", type: "page", route: "/portfolio/funds" },
  { symbol: "MONITOR", name: "Open Model Monitor", type: "page", route: "/model-monitor" },
  { symbol: "ALERTS", name: "Open Alerts", type: "page", route: "/alerts" },
  { symbol: "SETTINGS", name: "Open Settings", type: "page", route: "/settings" },
];

export function CommandPalette() {
  const router = useRouter();
  const { commandPaletteOpen, closeCommandPalette } = useUIStore();
  const [query, setQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [liveResults, setLiveResults] = useState<SearchItem[]>([]);
  const [isSearching, setIsSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [retryCount, setRetryCount] = useState(0);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const trimmedQuery = query.trim();
  const debouncedQuery = useDebounce(trimmedQuery, 250);

  // Reset transient state when closing palette
  useEffect(() => {
    if (!commandPaletteOpen) {
      setSearchError(null);
      setIsSearching(false);
      return;
    }
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previousOverflow;
    };
  }, [commandPaletteOpen]);

  useEffect(() => {
    if (trimmedQuery.length < 2) {
      setLiveResults([]);
      setIsSearching(false);
      setSearchError(null);
    }
  }, [trimmedQuery]);

  useEffect(() => {
    if (!commandPaletteOpen || debouncedQuery.length < 2) {
      return;
    }

    const controller = new AbortController();
    setIsSearching(true);
    setSearchError(null);

    marketApi
      .search(debouncedQuery, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const mapped: SearchItem[] = res.results.map((r) => ({
          symbol: r.ticker,
          name: r.name,
          type: (r.asset_type.toLowerCase() as SearchItem["type"]) || "stock",
          exchange: r.exchange,
        }));
        setLiveResults(mapped);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof Error && error.name === "AbortError") return;
        setLiveResults([]);
        setSearchError(
          error instanceof Error ? error.message : "Could not search symbols right now."
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsSearching(false);
        }
      });

    return () => controller.abort();
  }, [debouncedQuery, commandPaletteOpen, retryCount]);

  const filteredItems = useMemo(() => {
    if (!trimmedQuery) return PAGE_SHORTCUTS;
    const normalized = trimmedQuery.toLowerCase();
    const matchingPages = PAGE_SHORTCUTS.filter(
      (item) =>
        item.symbol.toLowerCase().includes(normalized) ||
        item.name.toLowerCase().includes(normalized)
    );
    return [...matchingPages, ...liveResults];
  }, [trimmedQuery, liveResults]);

  const handleSelect = useCallback(
    (item: SearchItem) => {
      if (item.type === "page" && item.route) {
        router.push(item.route);
      } else {
        router.push(getMarketRoute(item));
      }
      closeCommandPalette();
      setQuery("");
      setSearchError(null);
    },
    [router, closeCommandPalette]
  );

  // Global keyboard shortcuts & listbox navigation
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (useUIStore.getState().commandPaletteOpen) {
          closeCommandPalette();
        } else {
          useUIStore.getState().openCommandPalette();
        }
        return;
      }

      if (!commandPaletteOpen) return;

      if (e.key === "Escape") {
        e.preventDefault();
        closeCommandPalette();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setSelectedIndex((i) => Math.min(i + 1, Math.max(0, filteredItems.length - 1)));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setSelectedIndex((i) => Math.max(i - 1, 0));
      } else if (e.key === "Enter") {
        e.preventDefault();
        const item = filteredItems[selectedIndex];
        if (item) handleSelect(item);
      }
    }

    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [commandPaletteOpen, closeCommandPalette, filteredItems, selectedIndex, handleSelect]);

  useEffect(() => {
    setSelectedIndex(0);
  }, [trimmedQuery]);

  useEffect(() => {
    const activeEl = itemRefs.current[selectedIndex];
    if (activeEl && typeof activeEl.scrollIntoView === "function") {
      activeEl.scrollIntoView({ block: "nearest" });
    }
  }, [selectedIndex]);

  if (!commandPaletteOpen) return null;

  const activeOptionId = filteredItems[selectedIndex]
    ? `cmd-option-${selectedIndex}`
    : undefined;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Command palette"
      className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[16vh]"
    >
      {/* Backdrop */}
      <div
        aria-hidden="true"
        className="absolute inset-0 bg-[var(--ds-overlay-backdrop,rgba(0,0,0,0.6))] backdrop-blur-sm"
        onClick={closeCommandPalette}
      />

      {/* Panel */}
      <div className="relative w-full max-w-lg overflow-hidden rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] shadow-[var(--ds-shadow-lg)] animate-fade-in">
        {/* Search Input */}
        <div className="flex items-center gap-3 border-b border-[var(--ds-border-subtle)] px-4 py-3">
          {isSearching ? (
            <Loader2
              aria-hidden="true"
              className="h-5 w-5 flex-shrink-0 animate-spin text-[var(--ds-color-primary-300)]"
            />
          ) : (
            <Search
              aria-hidden="true"
              className="h-5 w-5 flex-shrink-0 text-[var(--ds-text-muted)]"
            />
          )}
          <input
            type="text"
            role="combobox"
            aria-expanded="true"
            aria-controls="command-palette-listbox"
            aria-activedescendant={activeOptionId}
            aria-autocomplete="list"
            placeholder="Search stocks, crypto, or jump to a page..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            autoFocus
            className="flex-1 bg-transparent text-sm text-[var(--ds-text-primary)] placeholder:text-[var(--ds-text-muted)] outline-none"
          />
          <kbd className="rounded border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--ds-text-muted)]">
            ESC
          </kbd>
        </div>

        {/* Results */}
        <div
          id="command-palette-listbox"
          role="listbox"
          aria-label="Search results"
          className="max-h-80 overflow-y-auto py-2 ds-scrollable"
        >
          {trimmedQuery.length === 0 && (
            <div className="px-4 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--ds-text-muted)]">
              Quick Actions
            </div>
          )}

          {searchError && (
            <div
              role="alert"
              className="mx-3 mb-2 flex items-center justify-between gap-2 rounded-[var(--ds-radius-lg)] border border-[rgba(221,53,93,0.3)] bg-[rgba(221,53,93,0.1)] px-3 py-2 text-xs text-[var(--ds-color-danger-500)]"
            >
              <span className="flex items-center gap-2 min-w-0">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span className="truncate">{searchError}</span>
              </span>
              <button
                type="button"
                onClick={() => setRetryCount((c) => c + 1)}
                className="shrink-0 font-semibold underline hover:no-underline"
              >
                Retry
              </button>
            </div>
          )}

          {filteredItems.length === 0 ? (
            <div className="px-4 py-6 text-center text-sm text-[var(--ds-text-secondary)]">
              {isSearching ? (
                <span className="inline-flex items-center gap-2">
                  <Loader2 className="h-4 w-4 animate-spin text-[var(--ds-color-primary-300)]" aria-hidden="true" />
                  Searching symbols for &ldquo;{trimmedQuery}&rdquo;...
                </span>
              ) : (
                <SearchEmptyState
                  query={trimmedQuery}
                  onClear={() => setQuery("")}
                  clearLabel="Clear search"
                />
              )}
            </div>
          ) : (
            filteredItems.map((item, idx) => {
              const Icon = typeIcons[item.type] ?? TrendingUp;
              const isSelected = idx === selectedIndex;
              return (
                <button
                  key={`${item.type}-${item.symbol}`}
                  ref={(el) => {
                    itemRefs.current[idx] = el;
                  }}
                  id={`cmd-option-${idx}`}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => handleSelect(item)}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  className={cn(
                    "flex w-full items-center gap-3 px-4 py-2.5 text-left transition-colors duration-100 focus-visible:outline-none",
                    isSelected
                      ? "bg-[var(--ds-surface-2)] text-[var(--ds-text-primary)]"
                      : "text-[var(--ds-text-secondary)] hover:bg-[var(--ds-surface-2)]"
                  )}
                >
                  <Icon
                    aria-hidden="true"
                    className={cn(
                      "h-4 w-4 flex-shrink-0",
                      isSelected ? "text-[var(--ds-color-primary-300)]" : "text-[var(--ds-text-muted)]"
                    )}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-semibold">
                        {item.symbol}
                      </span>
                      {item.exchange && (
                        <span className="rounded bg-[var(--ds-surface-3)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--ds-text-secondary)]">
                          {item.exchange}
                        </span>
                      )}
                    </div>
                    <div className="truncate text-xs text-[var(--ds-text-muted)]">
                      {item.name}
                    </div>
                  </div>
                  {isSelected && (
                    <ArrowRight
                      aria-hidden="true"
                      className="h-3.5 w-3.5 flex-shrink-0 text-[var(--ds-color-primary-300)]"
                    />
                  )}
                </button>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
