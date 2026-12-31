"use client";

import { useEffect, useState } from "react";
import { WifiOff } from "lucide-react";
import { usePathname } from "@/i18n/navigation";
import { ErrorBoundary, cn } from "@neuroquant/ui";
import { useUIStore } from "@/stores/ui-store";
import { usePriceFeed } from "@/hooks/usePriceFeed";
import { alertsApi } from "@/lib/api-client";
import { Sidebar } from "./sidebar";
import { Topbar } from "./topbar";
import { CommandPalette } from "./command-palette";
import { BottomNav } from "./bottom-nav";

const NIFTY_FEED_SYMBOLS = ["NIFTY50"];

export function AppShell({ children }: { children: React.ReactNode }) {
  const { sidebarCollapsed, mobileSidebarOpen, closeMobileSidebar } = useUIStore();
  const { status: connectionStatus } = usePriceFeed(NIFTY_FEED_SYMBOLS);
  const [alertCount, setAlertCount] = useState<number>(0);
  const [isOnline, setIsOnline] = useState<boolean>(true);
  const pathname = usePathname();

  useEffect(() => {
    if (typeof window === "undefined") return;
    setIsOnline(window.navigator.onLine);
    const handleOnline = () => setIsOnline(true);
    const handleOffline = () => setIsOnline(false);
    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);
    return () => {
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
    };
  }, []);

  useEffect(() => {
    let mounted = true;

    async function loadAlerts(): Promise<void> {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        return;
      }
      try {
        const data = await alertsApi.getHistory(20);
        if (!mounted) {
          return;
        }
        setAlertCount(data.length);
      } catch {
        // Keep the last known alert count instead of flickering to 0 on transient errors
      }
    }

    void loadAlerts();
    const intervalId = setInterval(() => {
      void loadAlerts();
    }, 30_000);

    const handleVisibility = () => {
      if (document.visibilityState === "visible") {
        void loadAlerts();
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);

    return () => {
      mounted = false;
      clearInterval(intervalId);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, []);

  const isTerminal = pathname === "/terminal" || pathname.startsWith("/terminal/");

  return (
    <div className="flex min-h-[100dvh] overflow-x-clip bg-[var(--nq-bg-base)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[70] focus:rounded-[var(--ds-radius-lg)] focus:bg-[var(--ds-surface-1)] focus:px-4 focus:py-2 focus:text-sm focus:font-semibold focus:text-[var(--ds-text-primary)] focus:shadow-[var(--ds-shadow-md)] focus:ring-2 focus:ring-[var(--ds-color-primary-300)]"
      >
        Skip to main content
      </a>
      <Sidebar />
      {mobileSidebarOpen ? (
        <button
          type="button"
          aria-label="Close navigation"
          onClick={closeMobileSidebar}
          className="fixed inset-0 z-30 bg-[var(--ds-overlay-backdrop,rgba(0,0,0,0.45))] backdrop-blur-[1px] lg:hidden"
        />
      ) : null}
      <div
        className={cn(
          "flex min-h-[100dvh] min-w-0 flex-1 flex-col overflow-hidden transition-[margin-left] duration-200 ease-out",
          sidebarCollapsed ? "lg:ml-16" : "lg:ml-56"
        )}
      >
        {!isOnline && (
          <div
            role="alert"
            className="flex items-center justify-center gap-2 border-b border-[rgba(221,53,93,0.35)] bg-[rgba(221,53,93,0.14)] px-4 py-1.5 text-xs font-medium text-[var(--ds-color-danger-500)]"
          >
            <WifiOff className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>You are offline. Changes and live quotes will resume when your connection returns.</span>
          </div>
        )}
        {!isTerminal && (
          <Topbar
            connectionStatus={connectionStatus}
            alertCount={alertCount}
          />
        )}
        <main
          id="main-content"
          className={cn("flex-1 min-h-0", !isTerminal && "p-3 sm:p-4 lg:p-6 mb-16 lg:mb-0")}
        >
          <ErrorBoundary resetKeys={[pathname]} compact={!isTerminal}>
            {children}
          </ErrorBoundary>
        </main>
      </div>
      <BottomNav />
      <CommandPalette />
    </div>
  );
}
