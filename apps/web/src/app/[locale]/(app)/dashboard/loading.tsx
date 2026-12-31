import { SkeletonDashboard } from "@neuroquant/ui";

export default function DashboardLoading(): JSX.Element {
  return <SkeletonDashboard statCount={4} withChart withTable label="Loading dashboard" />;
}
