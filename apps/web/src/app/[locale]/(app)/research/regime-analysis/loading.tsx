import { SkeletonCard, SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingRegimeAnalysisPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading regime analysis" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[2fr_1fr]">
        <div className="space-y-4">
          <SkeletonChart height={160} label="Loading regime bands" />
          <SkeletonChart height={240} label="Loading conditional volatility" />
        </div>
        <div className="space-y-4">
          <SkeletonCard lines={4} />
          <SkeletonChart height={200} label="Loading transition matrix" />
        </div>
      </div>
    </div>
  );
}
