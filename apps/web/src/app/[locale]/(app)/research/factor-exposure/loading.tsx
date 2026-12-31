import { SkeletonCard, SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingFactorExposurePage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading factor exposure" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <SkeletonChart height={320} label="Loading factor exposures" />
      <SkeletonCard lines={3} />
    </div>
  );
}
