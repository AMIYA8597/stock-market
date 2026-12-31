import { SkeletonDashboard } from "@neuroquant/ui";

export default function LoadingAdminPage(): JSX.Element {
  return (
    <div className="p-6">
      <SkeletonDashboard statCount={4} withChart={false} withTable label="Loading admin console" />
    </div>
  );
}
