"use client";

import { EmptyState } from "@neuroquant/ui";
import { Calendar } from "lucide-react";

export default function CalendarTab(): JSX.Element {
  return (
    <div className="flex h-full min-h-[160px] w-full items-center justify-center p-4">
      <EmptyState
        icon={<Calendar className="h-5 w-5" />}
        compact
        title="Economic calendar unavailable"
        description="Live macro events, central bank decisions, and CPI schedules are not connected to a data provider yet."
      />
    </div>
  );
}
