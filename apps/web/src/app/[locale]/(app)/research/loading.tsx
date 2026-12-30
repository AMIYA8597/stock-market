import { SkeletonCard, SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingResearchPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading research" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <SkeletonChart height={280} label="Loading research visualization" />
      <div className="grid gap-4 md:grid-cols-2">
        {Array.from({ length: 4 }, (_, i) => (
          <SkeletonCard key={`research-load-${i}`} lines={3} />
        ))}
      </div>
    </div>
  );
}
