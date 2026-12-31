import { SkeletonCard, SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingExplainabilitySymbolPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading symbol explainability" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <div className="grid gap-4 lg:grid-cols-2">
        <SkeletonChart height={300} label="Loading SHAP waterfall" />
        <SkeletonChart height={300} label="Loading attention weights" />
      </div>
      <SkeletonCard lines={4} />
    </div>
  );
}
