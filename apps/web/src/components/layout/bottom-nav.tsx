"use client";

import { Link, usePathname } from "@/i18n/navigation";
import { LayoutDashboard, TrendingUp, Briefcase, Menu, TerminalSquare } from "lucide-react";
import { cn } from "@neuroquant/ui";
import { useUIStore } from "@/stores/ui-store";

export function BottomNav() {
  const pathname = usePathname();
  const { mobileSidebarOpen, toggleMobileSidebar } = useUIStore();

  const primaryRoutes = [
    { label: "Terminal", href: "/terminal", icon: TerminalSquare },
    { label: "Markets", href: "/markets", icon: TrendingUp },
    { label: "Dashboard", href: "/dashboard", icon: LayoutDashboard },
    { label: "Portfolio", href: "/portfolio", icon: Briefcase },
  ];

  return (
    <nav
      aria-label="Mobile navigation"
      className="fixed bottom-0 left-0 z-40 w-full border-t border-nq-border bg-[var(--ds-surface-glass)] pb-[env(safe-area-inset-bottom)] backdrop-blur-xl lg:hidden"
    >
      <div className="flex h-16 items-center justify-around px-2">
        {primaryRoutes.map((route) => {
          const isActive = pathname === route.href || pathname.startsWith(route.href + "/");
          const Icon = route.icon;
          return (
            <Link
              key={route.href}
              href={route.href}
              aria-current={isActive ? "page" : undefined}
              className={cn(
                "flex flex-1 flex-col items-center justify-center gap-1 rounded-lg py-2 transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]",
                isActive ? "text-nq-accent" : "text-nq-text-secondary hover:text-nq-text-primary"
              )}
            >
              <Icon className="h-5 w-5" aria-hidden="true" />
              <span className="text-[10px] font-medium">{route.label}</span>
            </Link>
          );
        })}
        <button
          type="button"
          onClick={toggleMobileSidebar}
          aria-expanded={mobileSidebarOpen}
          aria-label="Open navigation menu"
          className="flex flex-1 flex-col items-center justify-center gap-1 rounded-lg py-2 text-nq-text-secondary transition-colors duration-150 hover:text-nq-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
          <span className="text-[10px] font-medium">Menu</span>
        </button>
      </div>
    </nav>
  );
}
