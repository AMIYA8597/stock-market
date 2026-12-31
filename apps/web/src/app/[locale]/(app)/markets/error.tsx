"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function MarketsError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Markets page failed to load" error={error} reset={reset} />;
}
