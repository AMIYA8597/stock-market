import { SkeletonCard, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingBillingPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading billing" className="mx-auto max-w-4xl space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader withActions={false} />
      <SkeletonCard lines={5} />
      <SkeletonCard lines={4} />
    </div>
  );
}
