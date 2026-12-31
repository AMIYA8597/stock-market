import React from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { cn } from "../lib/utils";
import { Button } from "./button";

export interface PaginationControlsProps {
  /** 1-indexed current page number. */
  page: number;
  /** Number of items shown per page. */
  pageSize: number;
  /** Total item count when known from the API or local array. */
  totalItems?: number;
  /** Number of items actually rendered on the current page (used when totalItems is unknown). */
  currentItemCount?: number;
  /** Explicit next-page indicator for cursor/offset APIs that do not return totalItems. */
  hasNextPage?: boolean;
  /** Called with the next 1-indexed page number. */
  onPageChange: (nextPage: number) => void;
  /** Optional callback to change page size. */
  onPageSizeChange?: (nextPageSize: number) => void;
  /** Available page size choices when onPageSizeChange is provided. */
  pageSizeOptions?: number[];
  /** Plural noun for summary text (e.g. "users", "alerts", "orders"). */
  itemLabel?: string;
  /** Disables navigation while a page request is in flight. */
  isLoading?: boolean;
  /** Optional container className. */
  className?: string;
}

export function PaginationControls({
  page,
  pageSize,
  totalItems,
  currentItemCount,
  hasNextPage,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = [10, 20, 50],
  itemLabel = "items",
  isLoading = false,
  className,
}: PaginationControlsProps): JSX.Element | null {
  const safePage = Math.max(1, page);
  const safePageSize = Math.max(1, pageSize);
  const hasKnownTotal = typeof totalItems === "number" && Number.isFinite(totalItems) && totalItems >= 0;
  const totalPages = hasKnownTotal ? Math.max(1, Math.ceil(totalItems / safePageSize)) : null;

  const canGoPrev = safePage > 1 && !isLoading;
  const canGoNext =
    !isLoading &&
    (hasNextPage !== undefined
      ? hasNextPage
      : totalPages !== null
        ? safePage < totalPages
        : false);

  const countOnPage =
    typeof currentItemCount === "number"
      ? currentItemCount
      : hasKnownTotal
        ? Math.max(0, Math.min(safePageSize, totalItems - (safePage - 1) * safePageSize))
        : 0;

  // Hide controls when everything fits on a single page and no next page exists.
  if (safePage === 1 && !canGoNext && (!hasKnownTotal || totalItems <= safePageSize) && !onPageSizeChange) {
    return null;
  }

  const startItem = countOnPage > 0 ? (safePage - 1) * safePageSize + 1 : 0;
  const endItem = countOnPage > 0 ? startItem + countOnPage - 1 : 0;

  return (
    <nav
      aria-label={`Pagination for ${itemLabel}`}
      className={cn(
        "flex flex-col gap-3 border-t border-[var(--ds-border-subtle)] px-4 py-3 text-xs text-[var(--ds-text-secondary)] sm:flex-row sm:items-center sm:justify-between",
        className,
      )}
    >
      <div className="flex flex-wrap items-center gap-3">
        <span>
          {hasKnownTotal ? (
            totalItems === 0 ? (
              `0 ${itemLabel}`
            ) : (
              <>
                Showing <span className="font-mono font-medium text-[var(--ds-text-primary)]">{startItem}–{endItem}</span> of{" "}
                <span className="font-mono font-medium text-[var(--ds-text-primary)]">{totalItems}</span> {itemLabel}
              </>
            )
          ) : countOnPage > 0 ? (
            <>
              Showing <span className="font-mono font-medium text-[var(--ds-text-primary)]">{startItem}–{endItem}</span> {itemLabel}
            </>
          ) : (
            `Page ${safePage}`
          )}
        </span>

        {onPageSizeChange ? (
          <label className="inline-flex items-center gap-1.5">
            <span>Rows</span>
            <select
              aria-label={`Rows per page for ${itemLabel}`}
              value={safePageSize}
              disabled={isLoading}
              onChange={(event) => onPageSizeChange(Number(event.target.value))}
              className="h-7 rounded border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-2 text-xs text-[var(--ds-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
            >
              {pageSizeOptions.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </select>
          </label>
        ) : null}
      </div>

      <div className="flex items-center justify-between gap-2 sm:justify-end">
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-7 px-2.5 text-xs"
          disabled={!canGoPrev}
          onClick={() => onPageChange(safePage - 1)}
          aria-label={`Previous page of ${itemLabel}`}
        >
          <ChevronLeft className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
          Previous
        </Button>

        <span className="min-w-[4.5rem] text-center font-mono text-[11px] text-[var(--ds-text-primary)]" aria-live="polite">
          {totalPages !== null ? `Page ${safePage} / ${totalPages}` : `Page ${safePage}`}
        </span>

        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-7 px-2.5 text-xs"
          disabled={!canGoNext}
          onClick={() => onPageChange(safePage + 1)}
          aria-label={`Next page of ${itemLabel}`}
        >
          Next
          <ChevronRight className="ml-1 h-3.5 w-3.5" aria-hidden="true" />
        </Button>
      </div>
    </nav>
  );
}
