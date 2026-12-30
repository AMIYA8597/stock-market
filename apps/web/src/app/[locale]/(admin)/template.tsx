import { PageTransition } from "@neuroquant/ui";

export default function AdminTemplate({ children }: { children: React.ReactNode }) {
  return <PageTransition variant="fade">{children}</PageTransition>;
}
