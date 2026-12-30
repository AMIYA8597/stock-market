/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unused-vars, prefer-const, react-hooks/exhaustive-deps, react/no-unescaped-entities, react/display-name */
"use client";

import { useState, useCallback, useEffect, useRef, useMemo } from "react";
import { createLogger, runOptimistic } from "@neuroquant/ui";

const log = createLogger("useTerminalData");
import { contractsApi } from "@/lib/contracts-api";
import { intelligenceApi } from "@/lib/intelligence-api";
import { watchlistApi } from "@/lib/api-client";
import { useSignalFeed } from "@/hooks/useSignalFeed";
import { useToastStore } from "@/stores/toast-store";
import type { SignalResponse } from "@/types/intelligence";

const DEFAULT_NIFTY50_SYMBOLS = [
  "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
  "HINDUNILVR", "ITC", "SBIN", "BHARTIARTL", "KOTAKBANK",
  "AXISBANK", "LT", "WIPRO", "HCLTECH", "ASIANPAINT",
  "MARUTI", "SUNPHARMA", "TITAN", "ULTRACEMCO", "BAJFINANCE",
  "NESTLEIND", "M&M", "TATASTEEL", "NTPC", "POWERGRID",
  "ONGC", "COALINDIA", "JSWSTEEL", "GRASIM", "ADANIENT",
  "ADANIPORTS", "BAJAJFINSV", "TECHM", "DRREDDY", "CIPLA",
  "DIVISLAB", "BRITANNIA", "APOLLOHOSP", "TATACONSUM", "HEROMOTOCO",
  "EICHERMOT", "BPCL", "SHREECEM", "INDUSINDBK", "HINDALCO",
  "SBILIFE", "HDFCLIFE", "TATAMOTORS", "BAJAJ-AUTO", "TRENT",
];

interface TerminalDataState {
  symbols: string[];
  wlLists: string[][];
  selectedSymbol: string;
  selectedSignal: SignalResponse | null;
  watchlistSignals: SignalResponse[];
  loading: boolean;
  refreshing: boolean;
  signalStreamStatus: "connected" | "reconnecting" | "disconnected";
  error: string | null;
  setSelectedSymbol: (symbol: string) => void;
  refresh: () => Promise<void>;
  addWatchlistSymbol: (symbol: string, listId?: number) => Promise<void>;
  removeWatchlistSymbol: (symbol: string, listId?: number) => Promise<void>;
}

const COMPUTING_RETRY_MS = 12_000;
const COMPUTING_RETRY_LIMIT = 5;

export const useTerminalData = (): TerminalDataState => {
  const [symbols, setSymbols] = useState<string[]>([]);
  const [wlLists, setWlLists] = useState<string[][]>([[], [], [], []]);
  const [selectedSymbol, setSelectedSymbol] = useState<string>("");
  const [selectedSignal, setSelectedSignal] = useState<SignalResponse | null>(null);
  const [watchlistSignals, setWatchlistSignals] = useState<SignalResponse[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const initializedRef = useRef<boolean>(false);
  const symbolsRef = useRef<string[]>([]);
  const wlListsRef = useRef<string[][]>([[], [], [], []]);
  wlListsRef.current = wlLists;
  const refreshAllRef = useRef<(background?: boolean, sourceSymbols?: string[]) => Promise<void>>();
  // Signals the backend labels "computing" are still being calculated
  // server-side (and cached when done); re-poll a few times to pick them up.
  const computingRetryRef = useRef<{ timer: ReturnType<typeof setTimeout> | null; attempts: number }>({ timer: null, attempts: 0 });
  const { signals: liveSignals, status: signalStreamStatus } = useSignalFeed(symbols);

  const loadSymbols = useCallback(async (): Promise<string[]> => {
    try {
      const [l0, l1, l2, l3] = await Promise.all([
        watchlistApi.getWatchlist(0),
        watchlistApi.getWatchlist(1),
        watchlistApi.getWatchlist(2),
        watchlistApi.getWatchlist(3),
      ]);
      const newLists = [l0.symbols || [], l1.symbols || [], l2.symbols || [], l3.symbols || []];
      setWlLists(newLists);

      const combined = Array.from(new Set(newLists.flat()));
      if (combined.length > 0) {
        symbolsRef.current = combined;
        setSymbols(combined);
        return combined;
      }
    } catch (err) {
      log.warn("Failed to load user watchlist, falling back to defaults", { error: err instanceof Error ? err.message : String(err) });
    }

    symbolsRef.current = DEFAULT_NIFTY50_SYMBOLS;
    setSymbols(DEFAULT_NIFTY50_SYMBOLS);
    setWlLists([DEFAULT_NIFTY50_SYMBOLS, [], [], []]);
    return DEFAULT_NIFTY50_SYMBOLS;
  }, []);

  const refreshAll = useCallback(
    async (background = false, sourceSymbols?: string[]): Promise<void> => {
      if (background && initializedRef.current) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError(null);
      const rawSymbolsToLoad = sourceSymbols ?? (symbolsRef.current.length > 0 ? symbolsRef.current : await loadSymbols());
      const symbolsToLoad = Array.from(new Set(rawSymbolsToLoad));
      if (symbolsToLoad.length === 0) {
        setLoading(false);
        setRefreshing(false);
        setError("No symbols available for terminal feed.");
        return;
      }

      if (!symbolsToLoad.includes(selectedSymbol)) {
        if (symbolsToLoad[0]) setSelectedSymbol(symbolsToLoad[0]);
      }

      const targetSymbol = symbolsToLoad.includes(selectedSymbol) ? selectedSymbol : (symbolsToLoad[0] ?? "");

      symbolsRef.current = symbolsToLoad;
      setSymbols(symbolsToLoad);

      try {
        const [bulkResult, singleResult] = await Promise.allSettled([
          intelligenceApi.getBulkSignals(symbolsToLoad),
          intelligenceApi.getSignal(targetSymbol),
        ]);

        const bulk = bulkResult.status === "fulfilled" ? bulkResult.value : [];
        const single = singleResult.status === "fulfilled" ? singleResult.value : null;

        if (singleResult.status === "rejected") {
          log.warn("Failed to fetch selected signal (model likely not trained yet)", { error: singleResult.reason instanceof Error ? singleResult.reason.message : String(singleResult.reason) });
        }

        setWatchlistSignals(bulk);
        setSelectedSignal(single);

        const stillComputing =
          bulk.some((item) => item.fallback_reason === "computing") || single?.fallback_reason === "computing";
        const retry = computingRetryRef.current;
        if (retry.timer) clearTimeout(retry.timer);
        retry.timer = null;
        if (stillComputing && retry.attempts < COMPUTING_RETRY_LIMIT) {
          retry.attempts += 1;
          retry.timer = setTimeout(() => {
            retry.timer = null;
            void refreshAllRef.current?.(true);
          }, COMPUTING_RETRY_MS);
        } else if (!stillComputing) {
          retry.attempts = 0;
        }

        if (bulk.length === 0 && bulkResult.status === "rejected") {
          setError("Signal feed unavailable — showing watchlist symbols without live data.");
        }
      } finally {
        initializedRef.current = true;
        setLoading(false);
        setRefreshing(false);
      }
    },
    [loadSymbols, selectedSymbol]
  );

  const refreshSelected = useCallback(
    async (background = true): Promise<void> => {
      if (!selectedSymbol) {
        return;
      }
      if (background && initializedRef.current) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError(null);
      try {
        const single = await intelligenceApi.getSignal(selectedSymbol);
        setSelectedSignal(single);
        initializedRef.current = true;
      } catch (err) {
        log.warn("Failed to fetch selected signal (model likely not trained yet)", { error: err instanceof Error ? err.message : String(err) });
        setSelectedSignal(null);
        initializedRef.current = true;
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [selectedSymbol]
  );

  // Keep a stable ref so the init effect doesn't re-fire when selectedSymbol changes
  refreshAllRef.current = refreshAll;

  const refresh = useCallback(async (): Promise<void> => {
    await refreshAll(true);
  }, [refreshAll]);

  useEffect(() => {
    let mounted = true;
    void (async () => {
      const loaded = await loadSymbols();
      if (!mounted) {
        return;
      }
      await refreshAllRef.current?.(false, loaded);
    })();

    const retry = computingRetryRef.current;
    return () => {
      mounted = false;
      if (retry.timer) clearTimeout(retry.timer);
      retry.timer = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadSymbols]);

  useEffect(() => {
    if (!initializedRef.current || !selectedSymbol) {
      return;
    }
    void refreshSelected(true);
  }, [refreshSelected, selectedSymbol]);

  useEffect(() => {
    if (liveSignals.size === 0) {
      return;
    }

    setWatchlistSignals((prev) =>
      prev.map((item) => {
        const incoming = liveSignals.get(item.symbol.toUpperCase());
        if (!incoming) {
          return item;
        }
        return {
          ...item,
          timestamp: incoming.timestamp,
          ensemble: {
            ...item.ensemble,
            signal: incoming.direction,
            direction: incoming.direction,
            confidence: incoming.confidence,
          },
        };
      })
    );

    setSelectedSignal((prev) => {
      if (!prev) {
        return prev;
      }
      const incoming = liveSignals.get(prev.symbol.toUpperCase());
      if (!incoming) {
        return prev;
      }
      return {
        ...prev,
        timestamp: incoming.timestamp,
        ensemble: {
          ...prev.ensemble,
          signal: incoming.direction,
          direction: incoming.direction,
          confidence: incoming.confidence,
        },
      };
    });
  }, [liveSignals]);

  useEffect(() => {
    if (!initializedRef.current) {
      return;
    }
    const id = setInterval(() => {
      void refreshAll(true);
    }, 120_000);

    return () => {
      clearInterval(id);
    };
  }, [refreshAll]);

  const addWatchlistSymbol = useCallback(async (symbol: string, listId: number = 0) => {
    const normalized = symbol.trim().toUpperCase();
    if (!normalized) return;

    const alreadyInList = (wlListsRef.current[listId] ?? []).some(
      (s) => s.toUpperCase() === normalized
    );
    const alreadyInSymbols = symbolsRef.current.some(
      (s) => s.toUpperCase() === normalized
    );

    await runOptimistic({
      snapshot: () => ({ alreadyInList, alreadyInSymbols }),
      apply: () => {
        if (!alreadyInList) {
          setWlLists((prev) => {
            const next = prev.map((list) => [...list]);
            const target = next[listId] ?? [];
            if (!target.some((s) => s.toUpperCase() === normalized)) {
              next[listId] = [...target, normalized];
            }
            return next;
          });
        }
        if (!alreadyInSymbols) {
          setSymbols((prev) =>
            prev.some((s) => s.toUpperCase() === normalized) ? prev : [...prev, normalized]
          );
        }
      },
      commit: () => watchlistApi.addSymbol(normalized, listId),
      rollback: (previous) => {
        if (!previous.alreadyInList) {
          setWlLists((prev) => {
            const next = prev.map((list) => [...list]);
            next[listId] = (next[listId] ?? []).filter(
              (s) => s.toUpperCase() !== normalized
            );
            return next;
          });
        }
        if (!previous.alreadyInSymbols) {
          setSymbols((prev) => prev.filter((s) => s.toUpperCase() !== normalized));
        }
      },
      onSuccess: (res) => {
        if (res.symbols) {
          setWlLists((prev) => {
            const newLists = [...prev];
            newLists[listId] = res.symbols;
            return newLists;
          });
          const updatedSymbols = Array.from(new Set([...symbolsRef.current, ...res.symbols]));
          setSymbols(updatedSymbols);
          void refreshAll(true, updatedSymbols);
        }
      },
      onError: (e) => {
        log.error("Failed to add symbol", e);
        useToastStore.getState().pushToast({
          title: `Failed to add ${normalized}`,
          message: e instanceof Error ? e.message : "Watchlist change was reverted.",
          tone: "error",
        });
      },
    });
  }, [refreshAll]);

  const removeWatchlistSymbol = useCallback(async (symbol: string, listId: number = 0) => {
    const normalized = symbol.trim().toUpperCase();
    if (!normalized) return;

    const currentList = wlListsRef.current[listId] ?? [];
    const removedIndex = currentList.findIndex((s) => s.toUpperCase() === normalized);
    const removedSymbol = removedIndex >= 0 ? currentList[removedIndex] : undefined;
    if (!removedSymbol) return;

    await runOptimistic({
      snapshot: () => ({ item: removedSymbol, index: removedIndex }),
      apply: () => {
        setWlLists((prev) => {
          const next = prev.map((list) => [...list]);
          next[listId] = (next[listId] ?? []).filter((s) => s.toUpperCase() !== normalized);
          return next;
        });
      },
      commit: () => watchlistApi.removeSymbol(normalized, listId),
      rollback: ({ item, index }) => {
        setWlLists((prev) => {
          const next = prev.map((list) => [...list]);
          const target = next[listId] ?? [];
          if (!target.some((s) => s.toUpperCase() === normalized)) {
            target.splice(Math.min(Math.max(0, index), target.length), 0, item);
          }
          next[listId] = target;
          return next;
        });
      },
      onSuccess: (res) => {
        setWlLists((prev) => {
          const newLists = [...prev];
          newLists[listId] = res.symbols || [];
          return newLists;
        });
      },
      onError: (e) => {
        log.error("Failed to remove symbol", e);
        useToastStore.getState().pushToast({
          title: `Failed to remove ${normalized}`,
          message: e instanceof Error ? e.message : "Watchlist change was reverted.",
          tone: "error",
        });
      },
    });
  }, []);

  return useMemo(
    () => ({
      symbols,
      wlLists,
      selectedSymbol,
      selectedSignal,
      watchlistSignals,
      loading,
      refreshing,
      signalStreamStatus,
      error,
      setSelectedSymbol,
      refresh: () => refreshAll(false),
      addWatchlistSymbol,
      removeWatchlistSymbol,
    }),
    [symbols, wlLists, selectedSymbol, selectedSignal, watchlistSignals, loading, refreshing, signalStreamStatus, error, setSelectedSymbol, refreshAll, addWatchlistSymbol, removeWatchlistSymbol]
  );
};
