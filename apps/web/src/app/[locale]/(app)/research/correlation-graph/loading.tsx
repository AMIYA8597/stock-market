import { SkeletonCard, SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingCorrelationGraphPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading correlation graph" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader />
      <SkeletonChart height={420} label="Loading correlation network" />
      <SkeletonCard lines={3} />
    </div>
  );
}
