import { SkeletonDashboard } from "@neuroquant/ui";

export default function LoadingBacktestingPage(): JSX.Element {
  return <SkeletonDashboard statCount={4} withChart withTable label="Loading backtesting" />;
}
