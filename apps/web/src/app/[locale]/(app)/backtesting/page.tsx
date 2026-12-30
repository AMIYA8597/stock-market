import type { Metadata } from "next";
import { redirect } from "@/i18n/navigation";

export const metadata: Metadata = { title: "Backtesting" };

export default function BacktestingPage({
  params,
}: {
  params: { locale: string };
}): never {
  return redirect({ href: "/backtest-lab", locale: params.locale });
}
