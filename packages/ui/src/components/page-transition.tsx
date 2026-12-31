import React from "react";
import { cn } from "../lib/utils";

export interface PageTransitionProps extends React.HTMLAttributes<HTMLDivElement> {
  /**
   * GPU-composited transition style:
   * - `"fade"` (default for dense app shells — keeps fixed/sticky descendants safe)
   * - `"fade-up"` (subtle vertical lift using translate3d for standalone/auth views)
   * - `"none"` (disable animation)
   */
  variant?: "fade" | "fade-up" | "none";
}

const variantClasses: Record<NonNullable<PageTransitionProps["variant"]>, string> = {
  fade: "ds-page-transition-fade",
  "fade-up": "ds-page-transition",
  none: "",
};

/**
 * Lightweight CSS-only route transition wrapper using GPU-composited opacity
 * and translate3d keyframes. Respects `prefers-reduced-motion` via global CSS
 * and uses `animation-fill-mode: backwards` so finished transforms never trap
 * `position: fixed` descendants.
 */
export function PageTransition({
  variant = "fade",
  className,
  children,
  ...props
}: PageTransitionProps): JSX.Element {
  return (
    <div
      data-transition={variant}
      className={cn(variantClasses[variant], className)}
      {...props}
    >
      {children}
    </div>
  );
}

export interface ViewTransitionProps extends React.HTMLAttributes<HTMLDivElement> {}

/** Lightweight transition wrapper for in-page view/tab switches. */
export function ViewTransition({
  className,
  children,
  ...props
}: ViewTransitionProps): JSX.Element {
  return (
    <div
      data-transition="view"
      className={cn("ds-view-transition", className)}
      {...props}
    >
      {children}
    </div>
  );
}
