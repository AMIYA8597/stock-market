"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function TerminalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Terminal failed to load" error={error} reset={reset} />;
}
