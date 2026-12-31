import { SkeletonPageHeader, SkeletonStat, SkeletonTable } from "@neuroquant/ui";

export default function LoadingPortfolioOrdersPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading order history" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <div className="grid gap-3 sm:grid-cols-3">
        <SkeletonStat />
        <SkeletonStat />
        <SkeletonStat />
      </div>
      <SkeletonTable rows={8} columns={7} label="Loading executed orders" />
    </div>
  );
}
