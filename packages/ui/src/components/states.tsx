"use client";

import * as React from "react";
import { Inbox, LayoutGrid, SearchX } from "lucide-react";
import { cn } from "../lib/utils";
import { Button } from "./button";

export interface EmptyStateAction {
  label: string;
  onClick: () => void;
  icon?: React.ReactNode;
}

export interface EmptyStateProps {
  icon?: React.ReactNode;
  title: string;
  description?: string;
  action?: React.ReactNode;
  secondaryAction?: React.ReactNode;
  primaryAction?: EmptyStateAction;
  variant?: "default" | "dashed" | "card";
  compact?: boolean;
  className?: string;
}

const emptyVariantClasses: Record<NonNullable<EmptyStateProps["variant"]>, string> = {
  default: "",
  dashed:
    "rounded-[var(--ds-radius-xl)] border border-dashed border-[var(--ds-border-strong)] bg-[var(--ds-surface-1)]/40",
  card:
    "rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] shadow-[var(--ds-shadow-sm)]",
};

export function EmptyState({
  icon,
  title,
  description,
  action,
  secondaryAction,
  primaryAction,
  variant = "default",
  compact = false,
  className,
}: EmptyStateProps) {
  const renderedPrimary =
    action ??
    (primaryAction ? (
      <Button type="button" size="sm" onClick={primaryAction.onClick}>
        {primaryAction.icon ? (
          <span aria-hidden="true" className="mr-1.5 inline-flex items-center">
            {primaryAction.icon}
          </span>
        ) : null}
        {primaryAction.label}
      </Button>
    ) : null);

  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center text-center",
        compact ? "px-4 py-6" : "px-6 py-12",
        emptyVariantClasses[variant],
        className
      )}
    >
      {icon && (
        <div
          aria-hidden="true"
          className={cn(
            "mb-3 flex items-center justify-center rounded-full border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] text-[var(--ds-text-muted)]",
            compact ? "h-10 w-10" : "h-12 w-12"
          )}
        >
          {icon}
        </div>
      )}
      <h3 className="text-sm font-semibold text-[var(--ds-text-primary)]">{title}</h3>
      {description && (
        <p className="mt-1 max-w-sm text-xs leading-relaxed text-[var(--ds-text-secondary)]">
          {description}
        </p>
      )}
      {(renderedPrimary || secondaryAction) && (
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
          {renderedPrimary}
          {secondaryAction}
        </div>
      )}
    </div>
  );
}

export interface SearchEmptyStateProps
  extends Omit<EmptyStateProps, "title" | "primaryAction"> {
  query?: string;
  title?: string;
  onClear?: () => void;
  clearLabel?: string;
}

export function SearchEmptyState({
  query,
  title,
  description,
  onClear,
  clearLabel = "Clear search",
  icon,
  compact = true,
  ...rest
}: SearchEmptyStateProps) {
  const trimmed = query?.trim();
  const resolvedTitle =
    title ?? (trimmed ? `No results for "${trimmed}"` : "No matching results");
  const resolvedDescription =
    description ??
    "Try adjusting your keywords, ticker symbol, or active filters to see more matches.";

  return (
    <EmptyState
      icon={icon ?? <SearchX className={compact ? "h-5 w-5" : "h-6 w-6"} />}
      title={resolvedTitle}
      description={resolvedDescription}
      primaryAction={onClear ? { label: clearLabel, onClick: onClear } : undefined}
      compact={compact}
      {...rest}
    />
  );
}

export interface ListEmptyStateProps extends Omit<EmptyStateProps, "icon"> {
  icon?: React.ReactNode;
}

export function ListEmptyState({
  icon,
  variant = "dashed",
  compact = true,
  ...rest
}: ListEmptyStateProps) {
  return (
    <EmptyState
      icon={icon ?? <Inbox className={compact ? "h-5 w-5" : "h-6 w-6"} />}
      variant={variant}
      compact={compact}
      {...rest}
    />
  );
}

export interface DashboardEmptyStateProps extends Omit<EmptyStateProps, "icon"> {
  icon?: React.ReactNode;
}

export function DashboardEmptyState({
  icon,
  variant = "card",
  compact = false,
  ...rest
}: DashboardEmptyStateProps) {
  return (
    <EmptyState
      icon={icon ?? <LayoutGrid className={compact ? "h-5 w-5" : "h-6 w-6"} />}
      variant={variant}
      compact={compact}
      {...rest}
    />
  );
}

export interface ErrorStateProps {
  title?: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
  action?: React.ReactNode;
  compact?: boolean;
  className?: string;
}

export function ErrorState({
  title = "Something went wrong",
  message,
  onRetry,
  retryLabel = "Try again",
  action,
  compact = false,
  className,
}: ErrorStateProps) {
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-center justify-center text-center",
        compact ? "px-4 py-6" : "px-6 py-12",
        className
      )}
    >
      <div
        aria-hidden="true"
        className={cn(
          "mb-3 flex items-center justify-center rounded-full bg-[rgba(221,53,93,0.14)] text-[var(--ds-color-danger-500)]",
          compact ? "h-10 w-10" : "h-12 w-12"
        )}
      >
        <svg className={compact ? "h-5 w-5" : "h-6 w-6"} fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
        </svg>
      </div>
      <h3 className="text-sm font-semibold text-[var(--ds-text-primary)]">{title}</h3>
      <p className="mt-1 max-w-md text-xs text-[var(--ds-text-secondary)]">{message}</p>
      {(onRetry || action) && (
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
          {onRetry && (
            <Button type="button" variant="secondary" size="sm" onClick={onRetry}>
              {retryLabel}
            </Button>
          )}
          {action}
        </div>
      )}
    </div>
  );
}

export interface LoadingStateProps {
  message?: string;
  compact?: boolean;
  className?: string;
}

export function LoadingState({ message = "Loading...", compact = false, className }: LoadingStateProps) {
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "flex flex-col items-center justify-center",
        compact ? "py-6" : "py-12",
        className
      )}
    >
      <svg
        aria-hidden="true"
        className={cn("animate-spin text-[var(--ds-color-primary-300)]", compact ? "h-5 w-5" : "h-8 w-8")}
        xmlns="http://www.w3.org/2000/svg"
        fill="none"
        viewBox="0 0 24 24"
      >
        <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
        <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
      </svg>
      <span className="mt-3 text-xs text-[var(--ds-text-secondary)]">{message}</span>
    </div>
  );
}
