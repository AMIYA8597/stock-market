"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function StocksError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Stocks view failed" error={error} reset={reset} compact />;
}
