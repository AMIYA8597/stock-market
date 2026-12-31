import { SkeletonPageHeader, SkeletonTable } from "@neuroquant/ui";

export default function LoadingTransactionsPage(): JSX.Element {
  return (
    <div role="status" aria-label="Loading transactions" className="space-y-6 p-4 sm:p-6">
      <SkeletonPageHeader withActions={false} />
      <SkeletonTable rows={8} columns={7} label="Loading order history" />
    </div>
  );
}
