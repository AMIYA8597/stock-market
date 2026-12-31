"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function PortfolioError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Portfolio page failed to load" error={error} reset={reset} />;
}
