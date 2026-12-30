import { SkeletonCard, SkeletonPageHeader } from "@neuroquant/ui";

export default function LoadingBlogPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading blog" className="mx-auto max-w-5xl space-y-6 p-6">
      <SkeletonPageHeader withActions={false} />
      <div className="grid gap-4 md:grid-cols-2">
        {Array.from({ length: 4 }, (_, i) => (
          <SkeletonCard key={i} lines={4} />
        ))}
      </div>
    </div>
  );
}
