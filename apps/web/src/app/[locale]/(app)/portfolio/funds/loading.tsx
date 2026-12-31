import { SkeletonCard, SkeletonPageHeader, SkeletonStat } from "@neuroquant/ui";

export default function LoadingPortfolioFundsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading funds" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader withActions={false} />
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <SkeletonStat />
        <SkeletonStat />
        <SkeletonStat />
      </div>
      <SkeletonCard lines={4} />
    </div>
  );
}
