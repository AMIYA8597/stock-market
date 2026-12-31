import { SkeletonList, SkeletonPageHeader, SkeletonStat } from "@neuroquant/ui";

export default function LoadingAlertsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading alerts" className="space-y-6 pb-8">
      <SkeletonPageHeader />
      <div className="grid gap-4 sm:grid-cols-3">
        {Array.from({ length: 3 }, (_, i) => (
          <SkeletonStat key={i} />
        ))}
      </div>
      <div className="grid grid-cols-12 gap-4">
        <div className="col-span-12 lg:col-span-7">
          <SkeletonList rows={5} withAvatar withTrailing label="Loading active alerts" />
        </div>
        <div className="col-span-12 lg:col-span-5">
          <SkeletonList rows={4} withTrailing={false} label="Loading alert history" />
        </div>
      </div>
    </div>
  );
}
