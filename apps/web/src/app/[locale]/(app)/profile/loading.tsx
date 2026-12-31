import { SkeletonAvatar, SkeletonCard, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingProfilePage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading profile" className="mx-auto max-w-3xl space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader withActions={false} />
      <div className="flex items-center gap-4">
        <SkeletonAvatar size="lg" />
        <SkeletonCard className="flex-1" lines={2} />
      </div>
      <SkeletonCard lines={4} />
    </div>
  );
}
