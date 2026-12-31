import { SkeletonChart, SkeletonList, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingBacktestLabPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading backtest lab" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-[2fr_3fr]">
        <SkeletonList rows={6} withTrailing={false} label="Loading parameters" />
        <SkeletonChart height={360} label="Loading backtest chart" />
      </div>
    </div>
  );
}
