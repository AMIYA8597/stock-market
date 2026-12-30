"use client";

import { useEffect, ReactNode } from "react";
import { SkeletonDashboard } from "@neuroquant/ui";
import { useRouter, usePathname } from "@/i18n/navigation";
import { useAuth } from "@/hooks/useAuth";

interface AuthGuardProps {
  children: ReactNode;
  fallback?: ReactNode;
}

function sanitizeNextPath(raw: string | null | undefined): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) {
    return "/dashboard";
  }
  if (/[\u0000-\u001f\u007f]/.test(raw) || raw.includes("..") || raw.includes("://")) {
    return "/dashboard";
  }
  return raw;
}

export function AuthGuard({ children, fallback }: AuthGuardProps): JSX.Element {
  const { isAuthenticated, isLoading, user, error } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (!isLoading && !isAuthenticated) {
      const safeNext = sanitizeNextPath(pathname);
      router.replace(`/login?nq_next=${encodeURIComponent(safeNext)}`);
    }
  }, [isLoading, isAuthenticated, router, pathname, error, user]);

  if (isLoading) {
    if (fallback) {
      return <>{fallback}</>;
    }
    return (
      <div className="min-h-screen w-full bg-[var(--bg-base)] p-4 sm:p-6">
        <SkeletonDashboard label="Loading session" />
      </div>
    );
  }

  // If not authenticated, we're redirecting, render nothing to avoid flash of content
  if (!isAuthenticated) {
    return <></>;
  }

  return <>{children}</>;
}
