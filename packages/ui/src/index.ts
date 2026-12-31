// Utilities
export { cn, formatPrice, formatCompact, formatPercent, formatVolume, getPriceColor, getPriceBgColor, getDirectionArrow } from "./lib/utils";
export { DEFAULT_DEBOUNCE_DELAY, debounce, type DebouncedFunction } from "./lib/debounce";
export { useDebounce, useDebouncedCallback } from "./lib/use-debounce";
export { useInView, type UseInViewOptions } from "./lib/use-in-view";
export {
  logger,
  createLogger,
  scrubLogText,
  scrubLogData,
  setLogContext,
  getLogContext,
  clearLogContext,
  setLogSink,
  getRecentLogs,
  clearRecentLogs,
  type LogLevel,
  type Logger,
  type StructuredLogEntry,
} from "./lib/logger";
export {
  runOptimistic,
  createOptimisticId,
  isOptimisticId,
  optimisticPrepend,
  optimisticUpdateById,
  optimisticRemoveById,
  type OptimisticOptions,
  type OptimisticOutcome,
} from "./lib/optimistic";

// Components
export { Avatar } from "./components/avatar";
export { LazyInView, type LazyInViewProps, LazyImage, type LazyImageProps } from "./components/lazy-media";
export { Badge, badgeVariants } from "./components/badge";
export { Button, buttonVariants } from "./components/button";
export { Card, CardHeader, CardFooter, CardTitle, CardDescription, CardContent, type CardProps } from "./components/card";
export { default as DarkModeToggle, type DarkModeToggleProps } from "./components/dark-mode-toggle";
export { DataTable, type Column, type DataTableProps } from "./components/data-table";
export { Drawer } from "./components/drawer";
export { Dropdown, DropdownTrigger, DropdownContent, DropdownItem, DropdownLabel, DropdownSeparator } from "./components/dropdown";
export { ErrorBoundary, type ErrorBoundaryProps } from "./components/error-boundary";
export { Input } from "./components/input";
export { Modal } from "./components/modal";
export { ConfirmDialog, type ConfirmDialogProps } from "./components/confirm-dialog";
export {
  PageTransition,
  ViewTransition,
  type PageTransitionProps,
  type ViewTransitionProps,
} from "./components/page-transition";
export {
  PaginationControls,
  type PaginationControlsProps,
} from "./components/pagination-controls";
export { RangeSlider, type RangeSliderProps } from "./components/range-slider";
export { Select } from "./components/select";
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
  type SkeletonProps,
  type SkeletonTextProps,
  type SkeletonAvatarProps,
  type SkeletonListProps,
  type SkeletonChartProps,
  type SkeletonPageHeaderProps,
  type SkeletonDashboardProps,
} from "./components/skeleton";
export { StatCard, type StatCardProps } from "./components/stat-card";
export { Table, TableHead, TableRow, TableCell } from "./components/table";
export { Tabs, TabsList, TabsTrigger, TabsContent, type TabsProps } from "./components/tabs";
export { Tooltip, type TooltipProps } from "./components/tooltip";

// Legacy components remaining
export { PriceDisplay, type PriceDisplayProps } from "./components/price-display";
export { RegimeBadge, type RegimeBadgeProps } from "./components/regime-badge";
export { Sparkline, type SparklineProps } from "./components/sparkline";
export {
  EmptyState,
  SearchEmptyState,
  ListEmptyState,
  DashboardEmptyState,
  ErrorState,
  LoadingState,
  type EmptyStateAction,
  type EmptyStateProps,
  type SearchEmptyStateProps,
  type ListEmptyStateProps,
  type DashboardEmptyStateProps,
  type ErrorStateProps,
  type LoadingStateProps,
} from "./components/states";
