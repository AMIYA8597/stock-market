"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function ResearchError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Research page failed to load" error={error} reset={reset} />;
}
