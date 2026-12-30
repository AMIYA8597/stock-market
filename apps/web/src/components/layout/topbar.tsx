"use client";

import { Search, Bell, Wifi, WifiOff, Command, Menu, Moon, Sun, User, LogOut } from "lucide-react";
import { useUIStore } from "@/stores/ui-store";
import { useAuth } from "@/hooks/useAuth";
import { Link } from "@/i18n/navigation";
import { Dropdown, DropdownTrigger, DropdownContent, DropdownItem, DropdownLabel, DropdownSeparator } from "@neuroquant/ui";

interface TopbarProps {
  connectionStatus: "connected" | "reconnecting" | "disconnected";
  alertCount?: number;
}

export function Topbar({ connectionStatus, alertCount = 0 }: TopbarProps) {
  const { openCommandPalette, mobileSidebarOpen, toggleMobileSidebar, themeMode, toggleThemeMode } = useUIStore();
  const { user, logout } = useAuth();

  const initials =
    user?.full_name
      ?.split(" ")
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0]?.toUpperCase())
      .join("") || "NQ";

  return (
    <header className="sticky top-0 z-30 border-b border-[var(--ds-border-subtle)] bg-[var(--ds-surface-glass)] px-4 py-3 backdrop-blur-2xl sm:px-6">
      <div className="mx-auto flex max-w-[1680px] items-center justify-between gap-3">
        {/* Search */}
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={toggleMobileSidebar}
            aria-expanded={mobileSidebarOpen}
            className="flex h-10 w-10 items-center justify-center rounded-[1rem] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]/70 text-[var(--nq-text-secondary)] transition-colors duration-150 hover:border-[var(--ds-border-strong)] hover:bg-[var(--ds-surface-3)] hover:text-[var(--nq-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)] lg:hidden"
            aria-label={mobileSidebarOpen ? "Close menu" : "Open menu"}
          >
            <Menu className="h-4 w-4" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={openCommandPalette}
            aria-label="Open command palette"
            className="hidden w-[min(34vw,360px)] items-center gap-2 rounded-[1rem] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]/70 px-3.5 py-2 text-sm text-[var(--nq-text-secondary)] transition-colors duration-150 hover:border-[var(--ds-border-strong)] hover:bg-[var(--ds-surface-3)] hover:text-[var(--nq-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)] sm:flex"
          >
            <Search className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span className="flex-1 truncate text-left">Search stocks, crypto, pages...</span>
            <kbd className="flex items-center gap-0.5 rounded-lg border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--nq-text-secondary)]">
              <Command className="h-2.5 w-2.5" aria-hidden="true" />K
            </kbd>
          </button>

          <button
            type="button"
            onClick={openCommandPalette}
            className="flex h-10 w-10 items-center justify-center rounded-[1rem] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]/70 text-[var(--nq-text-secondary)] transition-colors duration-150 hover:border-[var(--ds-border-strong)] hover:bg-[var(--ds-surface-3)] hover:text-[var(--nq-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)] sm:hidden"
            aria-label="Open search"
          >
            <Search className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        {/* Right section */}
        <div className="flex items-center gap-2 sm:gap-3">
          {/* Connection status */}
          <div
            role="status"
            aria-live="polite"
            className="hidden items-center gap-1.5 rounded-full border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]/60 px-2.5 py-1 sm:flex"
          >
            {connectionStatus === "connected" ? (
              <Wifi className="h-3.5 w-3.5 text-[var(--nq-bull)]" aria-hidden="true" />
            ) : connectionStatus === "reconnecting" ? (
              <Wifi className="h-3.5 w-3.5 motion-safe:animate-pulse text-[var(--nq-warning)]" aria-hidden="true" />
            ) : (
              <WifiOff className="h-3.5 w-3.5 text-[var(--nq-bear)]" aria-hidden="true" />
            )}
            <span className="text-[10px] font-medium uppercase tracking-[0.14em] text-[var(--nq-text-secondary)]">
              {connectionStatus === "connected" ? "Live" : connectionStatus === "reconnecting" ? "Reconnecting" : "Offline"}
            </span>
          </div>

          {/* Theme toggle */}
          <button
            type="button"
            onClick={toggleThemeMode}
            className="flex h-10 w-10 items-center justify-center rounded-[1rem] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]/70 text-[var(--nq-text-secondary)] transition-colors duration-150 hover:border-[var(--ds-border-strong)] hover:bg-[var(--ds-surface-3)] hover:text-[var(--nq-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
            aria-label={themeMode === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            title={themeMode === "dark" ? "Switch to light mode" : "Switch to dark mode"}
          >
            {themeMode === "dark" ? (
              <Sun className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Moon className="h-4 w-4" aria-hidden="true" />
            )}
          </button>

          {/* Notifications */}
          <Link
            href="/notifications"
            aria-label={alertCount > 0 ? `View notifications (${alertCount})` : "View notifications"}
            className="relative flex h-10 w-10 items-center justify-center rounded-[1rem] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]/70 text-[var(--nq-text-secondary)] transition-colors duration-150 hover:border-[var(--ds-border-strong)] hover:bg-[var(--ds-surface-3)] hover:text-[var(--nq-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
          >
            <Bell className="h-4 w-4" aria-hidden="true" />
            {alertCount > 0 && (
              <span
                aria-hidden="true"
                className="absolute -right-0.5 -top-0.5 flex h-4 min-w-[1rem] items-center justify-center rounded-full bg-[var(--nq-bear)] px-1 text-[9px] font-bold tabular-nums text-white"
              >
                {alertCount > 9 ? "9+" : alertCount}
              </span>
            )}
          </Link>

          {/* Profile */}
          <Dropdown>
            <DropdownTrigger
              className="flex h-9 w-9 items-center justify-center rounded-full bg-[linear-gradient(135deg,var(--nq-accent),#65f7d2)] text-sm font-bold text-black shadow-[0_8px_20px_rgba(0,212,245,0.18)] outline-none transition-transform duration-150 hover:scale-105 focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--ds-surface-app)]"
              aria-label="User profile"
            >
              {initials}
            </DropdownTrigger>
            <DropdownContent align="end">
              <DropdownLabel className="truncate">{user?.email ?? "Account"}</DropdownLabel>
              <DropdownSeparator />
              <DropdownItem asChild>
                <Link href="/profile" className="flex items-center gap-2">
                  <User className="h-4 w-4" aria-hidden="true" />
                  Profile
                </Link>
              </DropdownItem>
              <DropdownSeparator />
              <DropdownItem
                onSelect={() => void logout()}
                className="flex items-center gap-2 text-[var(--nq-bear)] data-[highlighted]:text-[var(--nq-bear)]"
              >
                <LogOut className="h-4 w-4" aria-hidden="true" />
                Sign Out
              </DropdownItem>
            </DropdownContent>
          </Dropdown>
        </div>
      </div>
    </header>
  );
}
