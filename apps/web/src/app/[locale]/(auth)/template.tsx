import { PageTransition } from "@neuroquant/ui";

export default function AuthTemplate({ children }: { children: React.ReactNode }) {
  return <PageTransition variant="fade-up">{children}</PageTransition>;
}
