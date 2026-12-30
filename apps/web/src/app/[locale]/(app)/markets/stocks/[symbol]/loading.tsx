import { SkeletonChart, SkeletonList, SkeletonPageHeader, SkeletonStat } from "@neuroquant/ui";

export default function LoadingSymbolPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading stock detail" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <SkeletonStat key={`sym-stat-${i}`} />
        ))}
      </div>
      <div className="grid gap-6 xl:grid-cols-[1.5fr_0.5fr]">
        <SkeletonChart height={360} label="Loading price chart" />
        <SkeletonList rows={5} withTrailing label="Loading signals" />
      </div>
    </div>
  );
}
