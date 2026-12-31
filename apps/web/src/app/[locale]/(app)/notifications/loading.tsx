import { SkeletonList, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingNotificationsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading notifications" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader withActions={false} />
      <SkeletonList rows={6} withAvatar label="Loading notifications list" />
    </div>
  );
}
