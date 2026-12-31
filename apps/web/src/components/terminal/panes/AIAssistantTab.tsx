"use client";

import { EmptyState } from "@neuroquant/ui";
import { Bot } from "lucide-react";
import type { SignalResponse } from "@/types/intelligence";

interface AIAssistantTabProps {
  signal?: SignalResponse | null;
}

export default function AIAssistantTab(props: AIAssistantTabProps): JSX.Element {
  void props;
  return (
    <div className="flex h-full min-h-[160px] w-full items-center justify-center p-4">
      <EmptyState
        icon={<Bot className="h-5 w-5" />}
        compact
        title="AI Quant Assistant coming soon"
        description="Interactive LLM chat is not connected to a backend assistant endpoint yet. Real model outputs are shown in the Signals and Explainability tabs."
      />
    </div>
  );
}
