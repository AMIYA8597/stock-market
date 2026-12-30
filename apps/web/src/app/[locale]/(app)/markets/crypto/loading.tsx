import { SkeletonCard } from "@neuroquant/ui";

export default function LoadingCryptoPage(): JSX.Element {
  return (
    <div
      role="status"
      aria-label="Loading crypto markets"
      className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"
    >
      {Array.from({ length: 6 }, (_, i) => (
        <SkeletonCard key={`crypto-load-${i}`} lines={2} />
      ))}
    </div>
  );
}
