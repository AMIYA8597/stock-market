import { PageTransition } from "@neuroquant/ui";

export default function AppTemplate({ children }: { children: React.ReactNode }) {
  return <PageTransition variant="fade" className="min-h-0 flex-1">{children}</PageTransition>;
}
