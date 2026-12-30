import { SkeletonCard, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingSignalsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading signals" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {Array.from({ length: 8 }, (_, i) => (
          <SkeletonCard key={i} lines={3} />
        ))}
      </div>
    </div>
  );
}
