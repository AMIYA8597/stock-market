import { PageTransition } from "@neuroquant/ui";

export default function OnboardingTemplate({ children }: { children: React.ReactNode }) {
  return <PageTransition variant="fade-up">{children}</PageTransition>;
}
