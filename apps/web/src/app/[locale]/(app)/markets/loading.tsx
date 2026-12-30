import { SkeletonCard, SkeletonPageHeader, SkeletonTable } from "@neuroquant/ui";

export default function LoadingMarketsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading markets" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {Array.from({ length: 6 }, (_, i) => (
          <SkeletonCard key={`mk-load-${i}`} lines={2} />
        ))}
      </div>
      <SkeletonTable rows={6} columns={4} label="Loading market instruments" />
    </div>
  );
}
