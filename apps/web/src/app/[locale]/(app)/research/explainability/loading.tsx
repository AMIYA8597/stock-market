import { SkeletonCard, SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingExplainabilityPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading explainability" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <SkeletonChart height={320} label="Loading feature attribution" />
      <SkeletonCard lines={4} />
    </div>
  );
}
