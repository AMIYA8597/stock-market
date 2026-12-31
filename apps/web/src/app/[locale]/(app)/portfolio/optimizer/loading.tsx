import { SkeletonChart, SkeletonPageHeader, SkeletonTable } from "@neuroquant/ui";

export default function LoadingPortfolioOptimizerPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading portfolio optimizer" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <SkeletonChart height={300} label="Loading efficient frontier" />
      <SkeletonTable rows={6} columns={4} label="Loading optimal weights" />
    </div>
  );
}
