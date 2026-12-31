import { Skeleton, SkeletonPageHeader, SkeletonTable } from "@neuroquant/ui";

export default function LoadingScreenerPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading screener" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid grid-cols-12 gap-4">
        <div className="col-span-12 space-y-3 rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-4 lg:col-span-3">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-9 w-full" />
          ))}
        </div>
        <div className="col-span-12 lg:col-span-9">
          <SkeletonTable rows={8} columns={6} label="Loading screener results" />
        </div>
      </div>
    </div>
  );
}
