import React from 'react';
import { cn } from "../lib/utils";
import { Skeleton } from "./skeleton";
import { EmptyState } from "./states";

interface Column<T> {
  key: string;
  label: string;
  render?: (value: unknown, row: T, index: number) => React.ReactNode;
  sortable?: boolean;
  width?: string;
  align?: 'left' | 'center' | 'right';
}

interface DataTableProps<T> {
  columns: Column<T>[];
  data: T[];
  rowKey: string | ((row: T, index: number) => string);
  onRowClick?: (row: T, index: number) => void;
  sortBy?: string;
  sortOrder?: 'asc' | 'desc';
  onSort?: (key: string) => void;
  className?: string;
  emptyState?: React.ReactNode;
  isLoading?: boolean;
  skeletonRows?: number;
}

function DataTable<T extends object>({
  columns,
  data,
  rowKey,
  onRowClick,
  sortBy,
  sortOrder = 'asc',
  onSort,
  className,
  emptyState = (
    <EmptyState
      compact
      title="No data available"
      description="There are no records to display right now."
    />
  ),
  isLoading = false,
  skeletonRows = 5,
}: DataTableProps<T>) {
  const getRowKey = (row: T, index: number) => {
    if (typeof rowKey === 'function') {
      return rowKey(row, index);
    }
    const value = (row as Record<string, unknown>)[rowKey];
    return String(value ?? index);
  };

  const alignClass = (align?: string) => {
    switch (align) {
      case 'center': return 'text-center';
      case 'right': return 'text-right';
      default: return 'text-left';
    }
  };

  const justifyClass = (align?: string) => {
    switch (align) {
      case 'center': return 'justify-center';
      case 'right': return 'justify-end';
      default: return 'justify-start';
    }
  };

  if (isLoading) {
    return (
      <div
        role="status"
        aria-label="Loading table data"
        className={cn('rounded-[var(--ds-radius-xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-4', className)}
      >
        <div className="space-y-2.5">
          {Array.from({ length: skeletonRows }).map((_, i) => (
            <Skeleton key={i} className="h-9 w-full" />
          ))}
        </div>
      </div>
    );
  }

  if (!data?.length) {
    return (
      <div
        className={cn(
          'rounded-[var(--ds-radius-xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-8 text-center text-sm text-[var(--ds-text-secondary)]',
          className
        )}
      >
        {emptyState}
      </div>
    );
  }

  return (
    <div className={cn('overflow-x-auto rounded-[var(--ds-radius-xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)]', className)}>
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)]">
            {columns.map((col) => {
              const isSorted = sortBy === col.key;
              const ariaSort = col.sortable
                ? isSorted
                  ? sortOrder === 'asc'
                    ? 'ascending'
                    : 'descending'
                  : 'none'
                : undefined;

              return (
                <th
                  key={col.key}
                  scope="col"
                  aria-sort={ariaSort}
                  className={cn(
                    'px-4 py-3 font-semibold text-[var(--ds-text-secondary)]',
                    alignClass(col.align),
                    col.width
                  )}
                >
                  {col.sortable ? (
                    <button
                      type="button"
                      onClick={() => onSort?.(col.key)}
                      className={cn(
                        'inline-flex w-full items-center gap-1.5 rounded transition-colors duration-150 hover:text-[var(--ds-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]',
                        justifyClass(col.align)
                      )}
                    >
                      <span>{col.label}</span>
                      {isSorted && (
                        <span aria-hidden="true" className="text-[var(--ds-color-primary-300)]">
                          {sortOrder === 'asc' ? '↑' : '↓'}
                        </span>
                      )}
                    </button>
                  ) : (
                    col.label
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {data.map((row, idx) => {
            const key = getRowKey(row, idx);
            return (
              <tr
                key={key}
                tabIndex={onRowClick ? 0 : undefined}
                className={cn(
                  'border-b border-[var(--ds-border-subtle)] transition-colors duration-150 last:border-b-0 hover:bg-[var(--ds-surface-2)]',
                  onRowClick && 'cursor-pointer focus-visible:bg-[var(--ds-surface-2)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ds-color-primary-300)]'
                )}
                onClick={() => onRowClick?.(row, idx)}
                onKeyDown={
                  onRowClick
                    ? (event) => {
                        if (event.key === 'Enter' || event.key === ' ') {
                          event.preventDefault();
                          onRowClick(row, idx);
                        }
                      }
                    : undefined
                }
              >
                {columns.map((col) => {
                  const rawValue = (row as Record<string, unknown>)[col.key];
                  return (
                    <td
                      key={`${key}-${col.key}`}
                      className={cn(
                        'px-4 py-3 text-[var(--ds-text-primary)]',
                        alignClass(col.align),
                        col.width
                      )}
                    >
                      {col.render
                        ? col.render(rawValue, row, idx)
                        : rawValue === null || rawValue === undefined || rawValue === ''
                          ? '—'
                          : String(rawValue)}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export { DataTable, type Column, type DataTableProps };
