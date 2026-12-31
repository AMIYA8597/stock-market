"use client";

import { useEffect } from "react";
import { Home } from "lucide-react";
import { Card, ErrorState } from "@neuroquant/ui";
import { Link } from "@/i18n/navigation";
import { extractRequestId, reportClientError } from "@/lib/observability";

export interface RouteErrorFallbackProps {
  title: string;
  error: Error & { digest?: string; requestId?: string };
  reset: () => void;
  compact?: boolean;
}

export function RouteErrorFallback({
  title,
  error,
  reset,
  compact = false,
}: RouteErrorFallbackProps): JSX.Element {
  const referenceId = extractRequestId(error);

  useEffect(() => {
    reportClientError(error, { source: "route_error_boundary" });
  }, [error]);

  return (
    <div
      className={
        compact
          ? "py-6"
          : "flex min-h-[60vh] items-center justify-center p-6"
      }
    >
      <Card className="w-full max-w-lg border-[rgba(221,53,93,0.3)] bg-[var(--ds-surface-1)]">
        <ErrorState
          title={title}
          message={error?.message || "An unexpected error occurred while loading this page."}
          onRetry={reset}
          retryLabel="Try again"
          compact={compact}
          action={
            <Link
              href="/dashboard"
              className="inline-flex h-8 items-center justify-center gap-1.5 rounded-[var(--ds-radius-lg)] px-3 text-xs font-semibold text-[var(--ds-text-primary)] transition-colors duration-150 hover:bg-[var(--ds-surface-2)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
            >
              <Home className="h-3.5 w-3.5" aria-hidden="true" />
              Dashboard
            </Link>
          }
        />
        {referenceId ? (
          <p className="border-t border-[var(--ds-border-subtle)] px-6 py-2.5 text-center font-mono text-[11px] text-[var(--ds-text-muted)]">
            Reference: {referenceId}
          </p>
        ) : null}
      </Card>
    </div>
  );
}
