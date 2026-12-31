import { SkeletonCard } from "@neuroquant/ui";

export default function LoadingStocksPage(): JSX.Element {
  return (
    <div
      role="status"
      aria-label="Loading stocks"
      className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"
    >
      {Array.from({ length: 9 }, (_, i) => (
        <SkeletonCard key={`stock-load-${i}`} lines={2} />
      ))}
    </div>
  );
}
