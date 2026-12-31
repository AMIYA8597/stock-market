import { SkeletonPageHeader, SkeletonText } from "@neuroquant/ui";

export default function LoadingBlogArticlePage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading article" className="mx-auto max-w-3xl space-y-6 px-4 py-12 sm:px-6">
      <SkeletonPageHeader withActions={false} />
      <SkeletonText lines={8} />
    </div>
  );
}
