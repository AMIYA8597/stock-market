"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function ModelMonitorError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Model Monitor failed to load" error={error} reset={reset} />;
}
