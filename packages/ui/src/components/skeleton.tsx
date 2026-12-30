import React from 'react';
import { cn } from "../lib/utils";

export interface SkeletonProps extends React.HTMLAttributes<HTMLDivElement> {
  /** Animation style: directional shimmer (default) or subtle pulse. */
  variant?: 'shimmer' | 'pulse';
}

const Skeleton = ({ className, variant = 'shimmer', ...props }: SkeletonProps) => (
  <div
    aria-hidden="true"
    className={cn(
      'rounded-[var(--ds-radius-lg)] bg-[var(--ds-surface-2)]/90',
      variant === 'shimmer' ? 'nq-shimmer' : 'motion-safe:animate-pulse',
      className
    )}
    {...props}
  />
);

export interface SkeletonTextProps {
  lines?: number;
  className?: string;
  lineClassName?: string;
}

const SkeletonText = ({ lines = 3, className, lineClassName }: SkeletonTextProps) => (
  <div aria-hidden="true" className={cn('space-y-2', className)}>
    {Array.from({ length: lines }).map((_, idx) => (
      <Skeleton
        key={idx}
        className={cn(
          'h-3.5',
          idx === lines - 1 && lines > 1 ? 'w-2/3' : 'w-full',
          lineClassName
        )}
      />
    ))}
  </div>
);

export interface SkeletonAvatarProps {
  size?: 'sm' | 'md' | 'lg';
  className?: string;
}

const avatarSizeClasses = {
  sm: 'h-8 w-8',
  md: 'h-10 w-10',
  lg: 'h-12 w-12',
} as const;

const SkeletonAvatar = ({ size = 'md', className }: SkeletonAvatarProps) => (
  <Skeleton
    className={cn('shrink-0 rounded-full', avatarSizeClasses[size], className)}
  />
);

const SkeletonStat = ({ className }: { className?: string }) => (
  <div
    aria-hidden="true"
    className={cn(
      'rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-5',
      className
    )}
  >
    <div className="flex items-start justify-between gap-4">
      <div className="flex-1 space-y-3">
        <Skeleton className="h-3 w-24" />
        <Skeleton className="h-7 w-32" />
        <Skeleton className="h-5 w-16 rounded-full" />
      </div>
      <Skeleton className="h-10 w-10 shrink-0" />
    </div>
  </div>
);

const SkeletonCard = ({ className, lines = 3 }: { className?: string; lines?: number }) => (
  <div
    aria-hidden="true"
    className={cn(
      'rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-5 space-y-3',
      className
    )}
  >
    <Skeleton className="h-5 w-1/3" />
    <SkeletonText lines={lines} />
  </div>
);

export interface SkeletonListProps {
  rows?: number;
  withAvatar?: boolean;
  withTrailing?: boolean;
  className?: string;
  label?: string;
}

const SkeletonList = ({
  rows = 5,
  withAvatar = false,
  withTrailing = true,
  className,
  label = 'Loading list',
}: SkeletonListProps) => (
  <div
    role="status"
    aria-label={label}
    className={cn('space-y-2.5', className)}
  >
    {Array.from({ length: rows }).map((_, idx) => (
      <div
        key={idx}
        aria-hidden="true"
        className="flex items-center gap-3 rounded-[var(--ds-radius-xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-3"
      >
        {withAvatar ? <SkeletonAvatar size="sm" /> : null}
        <div className="min-w-0 flex-1 space-y-2">
          <Skeleton className="h-3.5 w-1/3" />
          <Skeleton className="h-3 w-1/2" />
        </div>
        {withTrailing ? <Skeleton className="h-5 w-16 shrink-0" /> : null}
      </div>
    ))}
  </div>
);

export interface SkeletonChartProps {
  height?: number | string;
  showHeader?: boolean;
  bars?: number;
  className?: string;
  label?: string;
}

const DEFAULT_BAR_HEIGHTS = [34, 52, 42, 68, 56, 76, 48, 62, 71, 44, 58, 82];

const SkeletonChart = ({
  height = 280,
  showHeader = true,
  bars = 12,
  className,
  label = 'Loading chart',
}: SkeletonChartProps) => {
  const heightStyle = typeof height === 'number' ? `${height}px` : height;

  return (
    <div
      role="status"
      aria-label={label}
      className={cn(
        'flex flex-col rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-4',
        className
      )}
    >
      {showHeader ? (
        <div aria-hidden="true" className="mb-4 flex items-center justify-between gap-4">
          <div className="space-y-2">
            <Skeleton className="h-4 w-36" />
            <Skeleton className="h-3 w-24" />
          </div>
          <div className="flex gap-1.5">
            <Skeleton className="h-7 w-10" />
            <Skeleton className="h-7 w-10" />
            <Skeleton className="h-7 w-10" />
          </div>
        </div>
      ) : null}
      <div
        aria-hidden="true"
        style={{ height: heightStyle }}
        className="flex flex-1 items-end gap-2 rounded-[var(--ds-radius-xl)] bg-[var(--ds-surface-2)]/40 p-4"
      >
        {Array.from({ length: bars }).map((_, idx) => (
          <Skeleton
            key={idx}
            className="flex-1 rounded-sm"
            style={{
              height: `${DEFAULT_BAR_HEIGHTS[idx % DEFAULT_BAR_HEIGHTS.length]}%`,
            }}
          />
        ))}
      </div>
    </div>
  );
};

const SkeletonTable = ({
  rows = 5,
  columns = 4,
  className,
  label = 'Loading table',
}: {
  rows?: number;
  columns?: number;
  className?: string;
  label?: string;
}) => (
  <div
    role="status"
    aria-label={label}
    className={cn(
      'overflow-hidden rounded-[var(--ds-radius-xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)]',
      className
    )}
  >
    <div
      aria-hidden="true"
      className="grid gap-3 border-b border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] p-3.5"
      style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
    >
      {Array.from({ length: columns }).map((_, idx) => (
        <Skeleton key={idx} className="h-3 w-3/4 bg-[var(--ds-surface-3)]" />
      ))}
    </div>
    <div aria-hidden="true" className="divide-y divide-[var(--ds-border-subtle)]">
      {Array.from({ length: rows }).map((_, rowIdx) => (
        <div
          key={rowIdx}
          className="grid gap-3 p-3.5"
          style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}
        >
          {Array.from({ length: columns }).map((_, colIdx) => (
            <Skeleton key={colIdx} className="h-4 w-full" />
          ))}
        </div>
      ))}
    </div>
  </div>
);

export interface SkeletonPageHeaderProps {
  withActions?: boolean;
  className?: string;
}

const SkeletonPageHeader = ({ withActions = true, className }: SkeletonPageHeaderProps) => (
  <div
    aria-hidden="true"
    className={cn('flex flex-wrap items-center justify-between gap-4', className)}
  >
    <div className="space-y-2">
      <Skeleton className="h-7 w-52" />
      <Skeleton className="h-4 w-72 max-w-[70vw]" />
    </div>
    {withActions ? (
      <div className="flex items-center gap-2">
        <Skeleton className="h-9 w-24" />
        <Skeleton className="h-9 w-28" />
      </div>
    ) : null}
  </div>
);

export interface SkeletonDashboardProps {
  statCount?: number;
  withChart?: boolean;
  withTable?: boolean;
  className?: string;
  label?: string;
}

const SkeletonDashboard = ({
  statCount = 4,
  withChart = true,
  withTable = true,
  className,
  label = 'Loading page',
}: SkeletonDashboardProps) => (
  <div
    role="status"
    aria-label={label}
    className={cn('space-y-6 pb-8', className)}
  >
    <SkeletonPageHeader />
    {statCount > 0 ? (
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: statCount }).map((_, idx) => (
          <SkeletonStat key={idx} />
        ))}
      </div>
    ) : null}
    {withChart ? (
      <div className="grid gap-6 xl:grid-cols-[1.2fr_0.8fr]">
        <SkeletonChart height={300} />
        <SkeletonList rows={5} withAvatar />
      </div>
    ) : null}
    {withTable ? <SkeletonTable rows={5} columns={5} /> : null}
  </div>
);

export {
  Skeleton,
  SkeletonText,
  SkeletonAvatar,
  SkeletonStat,
  SkeletonCard,
  SkeletonList,
  SkeletonChart,
  SkeletonTable,
  SkeletonPageHeader,
  SkeletonDashboard,
};
