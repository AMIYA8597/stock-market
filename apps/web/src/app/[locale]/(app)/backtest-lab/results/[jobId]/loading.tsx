import { SkeletonDashboard } from "@neuroquant/ui";

export default function LoadingBacktestResultPage(): JSX.Element {
  return <SkeletonDashboard statCount={4} withChart withTable label="Loading backtest results" />;
}
