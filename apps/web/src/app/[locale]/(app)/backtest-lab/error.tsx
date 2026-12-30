"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function BacktestLabError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Backtest Lab failed to load" error={error} reset={reset} />;
}
