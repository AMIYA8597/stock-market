import { SkeletonCard, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingPricingPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading pricing" className="mx-auto max-w-6xl space-y-6 p-6">
      <SkeletonPageHeader withActions={false} />
      <div className="grid gap-4 md:grid-cols-3">
        {Array.from({ length: 3 }, (_, i) => (
          <SkeletonCard key={i} lines={5} />
        ))}
      </div>
    </div>
  );
}
