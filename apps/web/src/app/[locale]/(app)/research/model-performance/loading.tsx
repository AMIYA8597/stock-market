import { SkeletonChart, SkeletonPageHeader, SkeletonTable } from "@neuroquant/ui";

export default function LoadingModelPerformancePage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading model performance" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <SkeletonChart height={300} label="Loading model performance chart" />
      <SkeletonTable rows={6} columns={5} label="Loading model metrics" />
    </div>
  );
}
