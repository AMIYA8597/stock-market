import { SkeletonChart, SkeletonPageHeader, SkeletonStat } from "@neuroquant/ui";

export default function LoadingModelMonitorPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading model monitor" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 8 }, (_, i) => (
          <SkeletonStat key={`monitor-load-${i}`} />
        ))}
      </div>
      <SkeletonChart height={300} label="Loading model performance chart" />
    </div>
  );
}
