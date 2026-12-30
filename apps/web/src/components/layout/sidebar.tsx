"use client";

import { Link, usePathname } from "@/i18n/navigation";
import {
  Monitor,
  LayoutDashboard,
  TrendingUp,
  Briefcase,
  Search,
  FlaskConical,
  BookOpen,
  Bell,
  Settings,
  Receipt,
  ChevronLeft,
  ChevronRight,
  Brain,
  Activity,
  Wallet,
} from "lucide-react";
import { cn } from "@neuroquant/ui";
import { useUIStore } from "@/stores/ui-store";
import { OrgSwitcher } from "./org-switcher";

const navItems = [
  { label: "Terminal", href: "/terminal", icon: LayoutDashboard },
  { label: "Markets", href: "/markets", icon: TrendingUp },
  { label: "Research", href: "/research", icon: BookOpen },
  { label: "Signals", href: "/signals", icon: Activity },
  { label: "Backtest Lab", href: "/backtest-lab", icon: FlaskConical },
  { label: "Portfolio", href: "/portfolio", icon: Briefcase },
  { label: "Orders", href: "/portfolio/orders", icon: Receipt },
  { label: "Wallet & Funds", href: "/portfolio/funds", icon: Wallet },
  { label: "Screener", href: "/screener", icon: Search },
  { label: "Alerts", href: "/alerts", icon: Bell },
  { label: "Model Monitor", href: "/model-monitor", icon: Monitor },
];

export function Sidebar() {
  const pathname = usePathname();
  const { sidebarCollapsed, toggleSidebar, mobileSidebarOpen, closeMobileSidebar } = useUIStore();

  return (
    <aside
      aria-label="Primary navigation"
      className={cn(
        "fixed left-0 top-0 z-40 flex h-[100dvh] flex-col border-r border-nq-border bg-nq-bg-secondary transition-[width,transform] duration-200 ease-out",
        "w-56 lg:translate-x-0",
        mobileSidebarOpen ? "translate-x-0" : "-translate-x-full lg:translate-x-0",
        sidebarCollapsed ? "lg:w-16" : "lg:w-56"
      )}
    >
      {/* Logo */}
      <div className="flex h-14 items-center gap-2 border-b border-nq-border px-4">
        <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-nq bg-nq-accent/10">
          <Brain className="h-5 w-5 text-nq-accent" aria-hidden="true" />
        </div>
        {(!sidebarCollapsed || mobileSidebarOpen) && (
          <span className="font-display text-base font-bold nq-gradient-text">
            NeuroQuant
          </span>
        )}
      </div>

      <OrgSwitcher collapsed={sidebarCollapsed} />

      {/* Navigation */}
      <nav className="flex-1 space-y-1 overflow-y-auto px-2 py-4 ds-scrollable">
        {navItems.map((item) => {
          const isActive =
            item.href === "/"
              ? pathname === "/"
              : pathname === item.href || pathname.startsWith(item.href + "/");
          const Icon = item.icon;

          return (
            <Link
              key={item.href}
              href={item.href}
              onClick={closeMobileSidebar}
              aria-current={isActive ? "page" : undefined}
              className={cn(
                "flex items-center gap-3 rounded-nq px-3 py-2 text-sm font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]",
                isActive
                  ? "bg-nq-accent/10 text-nq-accent"
                  : "text-nq-text-secondary hover:bg-nq-bg-card hover:text-nq-text-primary",
                sidebarCollapsed && "lg:justify-center lg:px-0"
              )}
              title={sidebarCollapsed ? item.label : undefined}
            >
              <Icon className={cn("h-4 w-4 flex-shrink-0", isActive && "text-nq-accent")} aria-hidden="true" />
              {(!sidebarCollapsed || mobileSidebarOpen) && <span>{item.label}</span>}
            </Link>
          );
        })}
      </nav>

      {/* Footer */}
      <div className="border-t border-nq-border p-2">
        <Link
          href="/settings"
          onClick={closeMobileSidebar}
          aria-current={pathname === "/settings" || pathname.startsWith("/settings/") ? "page" : undefined}
          title={sidebarCollapsed ? "Settings" : undefined}
          className={cn(
            "flex items-center gap-3 rounded-nq px-3 py-2 text-sm text-nq-text-secondary transition-colors duration-150 hover:bg-nq-bg-card hover:text-nq-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]",
            (pathname === "/settings" || pathname.startsWith("/settings/")) && "bg-nq-accent/10 text-nq-accent",
            sidebarCollapsed && "lg:justify-center lg:px-0"
          )}
        >
          <Settings className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
          {(!sidebarCollapsed || mobileSidebarOpen) && <span>Settings</span>}
        </Link>

        <button
          type="button"
          onClick={toggleSidebar}
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!sidebarCollapsed}
          title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          className="mt-1 hidden w-full items-center justify-center rounded-nq py-2 text-nq-text-tertiary transition-colors duration-150 hover:bg-nq-bg-card hover:text-nq-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)] lg:flex"
        >
          {sidebarCollapsed ? (
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          ) : (
            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
          )}
        </button>
      </div>
    </aside>
  );
}
