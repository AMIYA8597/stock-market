"use client";

import { useEffect } from "react";
import { extractRequestId, reportClientError } from "@/lib/observability";

export interface GlobalErrorProps {
  error: Error & { digest?: string; requestId?: string };
  reset: () => void;
}

/**
 * Root Next.js App Router recovery boundary.
 *
 * Route-level error.tsx files cannot catch errors thrown by the root layout;
 * this boundary logs a scrubbed client error event and gives users a safe
 * recovery action.
 */
export default function GlobalError({ error, reset }: GlobalErrorProps): JSX.Element {
  const referenceId = extractRequestId(error);

  useEffect(() => {
    reportClientError(error, { source: "global_error_boundary" });
  }, [error]);

  return (
    <html lang="en">
      <body
        style={{
          margin: 0,
          minHeight: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          backgroundColor: "#0b0f17",
          color: "#f3f4f6",
          fontFamily: "system-ui, -apple-system, sans-serif",
          padding: "24px",
        }}
      >
        <div
          style={{
            maxWidth: "460px",
            width: "100%",
            borderRadius: "12px",
            border: "1px solid rgba(221, 53, 93, 0.35)",
            backgroundColor: "#111827",
            padding: "24px",
            textAlign: "center",
          }}
        >
          <h1 style={{ fontSize: "18px", fontWeight: 600, margin: "0 0 8px" }}>
            Something went wrong
          </h1>
          <p style={{ fontSize: "14px", color: "#9ca3af", margin: "0 0 20px", lineHeight: 1.5 }}>
            An unexpected error interrupted rendering. You can safely retry or return to the
            dashboard.
          </p>
          <div style={{ display: "flex", gap: "12px", justifyContent: "center" }}>
            <button
              type="button"
              onClick={reset}
              style={{
                padding: "8px 16px",
                borderRadius: "8px",
                border: "none",
                backgroundColor: "#2563eb",
                color: "#ffffff",
                fontWeight: 600,
                fontSize: "13px",
                cursor: "pointer",
              }}
            >
              Try again
            </button>
            <a
              href="/dashboard"
              style={{
                padding: "8px 16px",
                borderRadius: "8px",
                border: "1px solid #374151",
                color: "#e5e7eb",
                textDecoration: "none",
                fontWeight: 600,
                fontSize: "13px",
              }}
            >
              Dashboard
            </a>
          </div>
          {referenceId ? (
            <p
              style={{
                marginTop: "16px",
                fontFamily: "monospace",
                fontSize: "11px",
                color: "#6b7280",
              }}
            >
              Reference: {referenceId}
            </p>
          ) : null}
        </div>
      </body>
    </html>
  );
}
