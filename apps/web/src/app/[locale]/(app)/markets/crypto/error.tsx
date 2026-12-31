"use client";

import { RouteErrorFallback } from "@/components/common/RouteErrorFallback";

export default function CryptoError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): JSX.Element {
  return <RouteErrorFallback title="Crypto view failed" error={error} reset={reset} compact />;
}
