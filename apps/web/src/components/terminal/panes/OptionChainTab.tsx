"use client";

import { EmptyState } from "@neuroquant/ui";
import { Layers } from "lucide-react";

interface OptionChainTabProps {
  currentPrice?: number;
}

export default function OptionChainTab(props: OptionChainTabProps): JSX.Element {
  void props;
  return (
    <div className="flex h-full min-h-[160px] w-full items-center justify-center p-4">
      <EmptyState
        icon={<Layers className="h-5 w-5" />}
        compact
        title="Option chain unavailable"
        description="Live NSE/BSE option chain Greeks, OI, and bid/ask quotes require a licensed exchange options feed. No synthetic quotes or order pre-fills are generated."
      />
    </div>
  );
}
