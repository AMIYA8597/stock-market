import { Skeleton } from "@neuroquant/ui";

export default function TerminalLoading(): JSX.Element {
  return (
    <div
      role="status"
      aria-label="Loading terminal"
      className="flex h-[100dvh] flex-col bg-[var(--bg-base)]"
    >
      {/* Topbar skeleton */}
      <div className="flex h-[var(--terminal-topbar-height)] shrink-0 items-center justify-between gap-4 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4">
        <Skeleton className="h-5 w-40" />
        <div className="hidden items-center gap-3 md:flex">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-5 w-20" />
        </div>
        <Skeleton className="h-7 w-28" />
      </div>

      {/* 3-pane workspace skeleton */}
      <div className="grid flex-1 min-h-0 grid-cols-1 terminal:grid-cols-[var(--terminal-sidebar-width)_minmax(0,1fr)_var(--terminal-signal-width)]">
        {/* Watchlist pane */}
        <div className="hidden flex-col gap-3 border-r border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 terminal:flex">
          <Skeleton className="h-9 w-full" />
          {Array.from({ length: 8 }).map((_, idx) => (
            <Skeleton key={idx} className="h-12 w-full" />
          ))}
        </div>

        {/* Chart pane */}
        <div className="flex flex-col gap-3 bg-[var(--bg-base)] p-4">
          <div className="flex items-center justify-between gap-4">
            <Skeleton className="h-7 w-48" />
            <div className="flex gap-2">
              <Skeleton className="h-7 w-12" />
              <Skeleton className="h-7 w-12" />
              <Skeleton className="h-7 w-12" />
            </div>
          </div>
          <Skeleton className="flex-1 min-h-[320px] w-full" />
        </div>

        {/* Signal pane */}
        <div className="hidden flex-col gap-3 border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 terminal:flex">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-32 w-full" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-44 w-full" />
        </div>
      </div>
    </div>
  );
}
