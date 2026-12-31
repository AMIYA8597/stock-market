"use client";

import React from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { AnimatePresence, motion } from 'framer-motion';
import { X } from 'lucide-react';
import { cn } from "../lib/utils";

export function Modal({
  open,
  onOpenChange,
  title,
  description,
  children,
  className,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: React.ReactNode;
  className?: string;
}): JSX.Element {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <AnimatePresence>
        {open ? (
          <Dialog.Portal key="ds-modal-portal" forceMount>
            <Dialog.Overlay key="ds-modal-overlay" forceMount asChild>
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.14 }}
                className="fixed inset-0 z-40 bg-[var(--ds-overlay-backdrop,rgba(0,0,0,0.55))] backdrop-blur-sm"
              />
            </Dialog.Overlay>
            <Dialog.Content
              key="ds-modal-content"
              forceMount
              asChild
              {...(description ? {} : { 'aria-describedby': undefined })}
            >
              <motion.div
                initial={{ opacity: 0, y: 10, scale: 0.98 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: 8, scale: 0.98 }}
                transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
                className={cn(
                  'fixed left-1/2 top-1/2 z-50 max-h-[85dvh] w-[min(92vw,560px)] -translate-x-1/2 -translate-y-1/2 overflow-y-auto',
                  'rounded-[var(--ds-radius-2xl)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-5 shadow-[var(--ds-shadow-lg)] focus:outline-none',
                  className
                )}
              >
                <div className="mb-4 flex items-start justify-between gap-3">
                  <div>
                    <Dialog.Title className="text-lg font-semibold text-[var(--ds-text-primary)]">{title}</Dialog.Title>
                    {description ? <Dialog.Description className="mt-1 text-sm text-[var(--ds-text-secondary)]">{description}</Dialog.Description> : null}
                  </div>
                  <Dialog.Close
                    aria-label="Close dialog"
                    className="rounded-[var(--ds-radius-lg)] p-1.5 text-[var(--ds-text-secondary)] transition-colors duration-150 hover:bg-[var(--ds-surface-2)] hover:text-[var(--ds-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
                  >
                    <X className="h-4 w-4" aria-hidden="true" />
                  </Dialog.Close>
                </div>
                {children}
              </motion.div>
            </Dialog.Content>
          </Dialog.Portal>
        ) : null}
      </AnimatePresence>
    </Dialog.Root>
  );
}
