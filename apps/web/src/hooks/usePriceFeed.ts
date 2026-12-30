"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { realtime, ConnectionStatus, isWsEnvelope } from "@/lib/realtime";

export interface LivePriceTick {
  symbol: string;
  price: number;
  change_pct: number;
  volume?: number;
  timestamp: string;
  source?: string;
}

export interface UsePriceFeedState {
  ticks: Map<string, LivePriceTick>;
  status: ConnectionStatus;
}

interface Subscriber {
  symbols: Set<string>;
  onUpdate: () => void;
}

const globalTicks = new Map<string, LivePriceTick>();
const subscribers = new Set<Subscriber>();
const pendingSubscribers = new Set<Subscriber>();

export function clearPriceFeedCache(): void {
  globalTicks.clear();
  pendingSubscribers.clear();
  for (const sub of subscribers) {
    sub.onUpdate();
  }
}

let initialized = false;
let rafId: number | null = null;
let timeoutId: ReturnType<typeof setTimeout> | null = null;

function flushUpdates() {
  rafId = null;
  timeoutId = null;
  const toNotify = Array.from(pendingSubscribers);
  pendingSubscribers.clear();
  for (const sub of toNotify) {
    if (subscribers.has(sub)) {
      sub.onUpdate();
    }
  }
}

function scheduleFlush() {
  if (rafId !== null || timeoutId !== null) return;
  if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
    rafId = window.requestAnimationFrame(flushUpdates);
  } else {
    timeoutId = setTimeout(flushUpdates, 16);
  }
}

function initGlobalListener() {
  if (initialized) return;
  initialized = true;
  realtime.onMessage((raw) => {
    if (!isWsEnvelope(raw) || raw.type !== "tick") return;

    const payload = raw.payload ?? {};
    if (!raw.symbol || typeof payload.price !== "number" || typeof raw.ts !== "string") return;

    const symbol = raw.symbol.toUpperCase();
    globalTicks.set(symbol, {
      symbol,
      price: payload.price,
      change_pct: typeof payload.change_pct === "number" ? payload.change_pct : 0,
      volume: typeof payload.volume === "number" ? payload.volume : undefined,
      timestamp: raw.ts,
      source: raw.source,
    });

    let queued = false;
    for (const sub of subscribers) {
      if (sub.symbols.has(symbol)) {
        pendingSubscribers.add(sub);
        queued = true;
      }
    }
    if (queued) {
      scheduleFlush();
    }
  });
}

function buildSubscribedSnapshot(symbolSet: Set<string>): Map<string, LivePriceTick> {
  const snapshot = new Map<string, LivePriceTick>();
  for (const symbol of symbolSet) {
    const tick = globalTicks.get(symbol);
    if (tick) {
      snapshot.set(symbol, tick);
    }
  }
  return snapshot;
}

export function usePriceFeed(symbols: string[]): UsePriceFeedState {
  const normalizedKey = useMemo(() => {
    const unique = Array.from(new Set(symbols.map((s) => s.toUpperCase()).filter(Boolean)));
    unique.sort();
    return unique.join(",");
  }, [symbols]);

  const symbolList = useMemo(
    () => (normalizedKey ? normalizedKey.split(",") : []),
    [normalizedKey]
  );

  const symbolSetRef = useRef<Set<string>>(new Set(symbolList));
  const subscriberRef = useRef<Subscriber | null>(null);
  const [localTicks, setLocalTicks] = useState<Map<string, LivePriceTick>>(() =>
    buildSubscribedSnapshot(new Set(symbolList))
  );
  const [status, setStatus] = useState<ConnectionStatus>("disconnected");

  useEffect(() => {
    const nextSet = new Set(symbolList);
    symbolSetRef.current = nextSet;
    if (subscriberRef.current) {
      subscriberRef.current.symbols = nextSet;
    }
    if (symbolList.length > 0) {
      realtime.subscribe(symbolList);
    }
    setLocalTicks(buildSubscribedSnapshot(nextSet));

    return () => {
      if (symbolList.length > 0) {
        realtime.unsubscribe(symbolList);
      }
    };
  }, [symbolList]);

  useEffect(() => {
    initGlobalListener();

    const subscriber: Subscriber = {
      symbols: symbolSetRef.current,
      onUpdate: () => {
        setLocalTicks(buildSubscribedSnapshot(symbolSetRef.current));
      },
    };
    subscriberRef.current = subscriber;

    subscribers.add(subscriber);
    const unsubscribeStatus = realtime.onStatusChange((newStatus) => {
      setStatus(newStatus);
    });

    return () => {
      subscribers.delete(subscriber);
      pendingSubscribers.delete(subscriber);
      subscriberRef.current = null;
      unsubscribeStatus();
    };
  }, []);

  return { ticks: localTicks, status };
}
