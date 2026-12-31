import { SkeletonChart, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingLeakageLabPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading leakage lab" className="space-y-6 p-6">
      <SkeletonPageHeader withActions={false} />
      <SkeletonChart height={400} label="Loading predicted vs actual scatter chart" />
    </div>
  );
}
