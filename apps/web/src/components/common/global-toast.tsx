"use client";

import { ToastViewport } from "@/modules/notifications/ToastViewport";

/**
 * Global toast host rendered in RootLayout.
 * Delegates to ToastViewport so manual store toasts and live signal alerts share one queue.
 */
export function GlobalToast(): JSX.Element {
  return <ToastViewport />;
}
