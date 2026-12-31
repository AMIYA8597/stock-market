import { SkeletonCard, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingSettingsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading settings" className="mx-auto max-w-4xl space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader withActions={false} />
      <SkeletonCard lines={4} />
      <SkeletonCard lines={4} />
    </div>
  );
}
