import { Compass } from "lucide-react";
import { Card, EmptyState } from "@neuroquant/ui";
import { Link } from "@/i18n/navigation";

export default function NotFound(): JSX.Element {
  return (
    <main className="flex min-h-[70vh] items-center justify-center bg-[var(--nq-bg-base)] p-6">
      <Card className="w-full max-w-md bg-[var(--ds-surface-1)]">
        <EmptyState
          icon={<Compass className="h-6 w-6" />}
          title="Page not found"
          description="The page you requested does not exist or may have moved."
          action={
            <Link
              href="/dashboard"
              className="inline-flex h-9 items-center justify-center rounded-[var(--ds-radius-lg)] bg-[var(--ds-color-primary-400)] px-4 text-xs font-semibold text-[var(--ds-text-invert)] transition-colors duration-150 hover:bg-[var(--ds-color-primary-300)]"
            >
              Back to Dashboard
            </Link>
          }
        />
      </Card>
    </main>
  );
}
