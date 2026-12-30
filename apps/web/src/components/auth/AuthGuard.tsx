"use client";

import { useEffect, ReactNode } from "react";
import { SkeletonDashboard } from "@neuroquant/ui";
import { useRouter, usePathname } from "@/i18n/navigation";
import { useAuth } from "@/hooks/useAuth";

interface AuthGuardProps {
  children: ReactNode;
  fallback?: ReactNode;
}

export function AuthGuard({ children, fallback }: AuthGuardProps): JSX.Element {
  const { isAuthenticated, isLoading, user, error } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (!isLoading && !isAuthenticated) {
      router.replace(`/login?next=${encodeURIComponent(pathname)}`);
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
