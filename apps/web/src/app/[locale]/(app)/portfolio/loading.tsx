import { SkeletonDashboard } from "@neuroquant/ui";

export default function LoadingPortfolioPage(): JSX.Element {
  return <SkeletonDashboard statCount={4} withChart withTable label="Loading portfolio" />;
}
