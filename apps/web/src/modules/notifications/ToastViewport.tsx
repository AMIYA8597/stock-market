"use client";

import { useEffect, useRef } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from 'lucide-react';
import { cn } from '@neuroquant/ui';
import { useToastStore, type ToastTone } from '@/stores/toast-store';
import { useSignalAlerts } from '@/hooks/useSignalAlerts';

const toneIcon: Record<ToastTone, typeof Info> = {
  success: CheckCircle2,
  error: AlertCircle,
  warning: AlertTriangle,
  info: Info,
};

const toneClass: Record<ToastTone, string> = {
  success: 'text-[var(--ds-color-success-500)]',
  error: 'text-[var(--ds-color-danger-500)]',
  warning: 'text-[var(--ds-color-warning-500)]',
  info: 'text-[var(--ds-color-primary-300)]',
};

const toneBorderClass: Record<ToastTone, string> = {
  success: 'border-[rgba(20,184,109,0.35)]',
  error: 'border-[rgba(221,53,93,0.4)]',
  warning: 'border-[rgba(210,139,16,0.35)]',
  info: 'border-[var(--ds-border-subtle)]',
};

export function ToastViewport(): JSX.Element {
  const { toasts, removeToast, addToast } = useToastStore();
  const { latestAlert } = useSignalAlerts();
  const lastSeenIdRef = useRef<string | null>(null);

  // useSignalAlerts owns a single shared /ws/alerts connection — react to its
  // latest alert here so all manual and live toasts share one accessible viewport.
  useEffect(() => {
    if (!latestAlert) return;
    const id = `${latestAlert.symbol}-${latestAlert.timestamp}`;
    if (lastSeenIdRef.current === id) return;
    lastSeenIdRef.current = id;

    const direction = latestAlert.direction ?? 'SIGNAL';
    const isBuy = direction.includes('BUY');
    const isSell = direction.includes('SELL');
    const variant = isBuy ? 'success' : isSell ? 'destructive' : 'info';

    addToast({
      id,
      title: latestAlert.symbol ? `${latestAlert.symbol} · ${direction}` : direction,
      description: latestAlert.message ?? '',
      variant,
      duration: 6000,
    });
  }, [latestAlert, addToast]);

  return (
    <div
      aria-label="Notifications"
      className="pointer-events-none fixed bottom-20 right-4 z-[60] flex w-[min(92vw,360px)] flex-col gap-2 lg:bottom-4"
    >
      <AnimatePresence initial={false}>
        {toasts.map((toast) => {
          const Icon = toneIcon[toast.tone];
          const isError = toast.tone === 'error';
          return (
            <motion.div
              key={toast.id}
              role={isError ? 'alert' : 'status'}
              aria-live={isError ? 'assertive' : 'polite'}
              initial={{ opacity: 0, y: 12, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8, scale: 0.98 }}
              transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
              className={cn(
                'pointer-events-auto rounded-[var(--ds-radius-xl)] border bg-[var(--ds-surface-2)] p-3.5 shadow-[var(--ds-shadow-md)] backdrop-blur-md',
                toneBorderClass[toast.tone]
              )}
            >
              <div className="flex items-start gap-2.5">
                <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', toneClass[toast.tone])} aria-hidden="true" />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-semibold text-[var(--ds-text-primary)]">{toast.title}</p>
                  {toast.message ? (
                    <p className="mt-0.5 text-xs text-[var(--ds-text-secondary)]">{toast.message}</p>
                  ) : null}
                  {toast.action ? (
                    <button
                      type="button"
                      onClick={() => {
                        toast.action?.onClick();
                        removeToast(toast.id);
                      }}
                      className="mt-2 text-xs font-semibold text-[var(--ds-color-primary-300)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
                    >
                      {toast.action.label}
                    </button>
                  ) : null}
                </div>
                <button
                  type="button"
                  aria-label="Dismiss notification"
                  onClick={() => removeToast(toast.id)}
                  className="shrink-0 rounded-[var(--ds-radius-lg)] p-1 text-[var(--ds-text-muted)] transition-colors duration-150 hover:bg-[var(--ds-surface-3)] hover:text-[var(--ds-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </div>
            </motion.div>
          );
        })}
      </AnimatePresence>
    </div>
  );
}
