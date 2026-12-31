"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function AppError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="This page failed to load" error={error} reset={reset} />;
}
