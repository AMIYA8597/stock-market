"use client";

import React from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { AnimatePresence, motion } from 'framer-motion';
import { X } from 'lucide-react';
import { cn } from "../lib/utils";

export function Drawer({
  open,
  onOpenChange,
  title,
  description,
  children,
  side = 'right',
  className,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: React.ReactNode;
  side?: 'left' | 'right';
  className?: string;
}): JSX.Element {
  const offset = side === 'right' ? '100%' : '-100%';

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <AnimatePresence>
        {open ? (
          <Dialog.Portal key="ds-drawer-portal" forceMount>
            <Dialog.Overlay key="ds-drawer-overlay" forceMount asChild>
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.14 }}
                className="fixed inset-0 z-40 bg-[var(--ds-overlay-backdrop,rgba(0,0,0,0.45))] backdrop-blur-sm"
              />
            </Dialog.Overlay>
            <Dialog.Content
              key="ds-drawer-content"
              forceMount
              asChild
              {...(description ? {} : { 'aria-describedby': undefined })}
            >
              <motion.div
                initial={{ x: offset }}
                animate={{ x: 0 }}
                exit={{ x: offset }}
                transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                className={cn(
                  'fixed top-0 z-50 flex h-[100dvh] w-[min(92vw,420px)] flex-col overflow-hidden border-[var(--ds-border-subtle)] bg-[var(--ds-surface-1)] p-4 shadow-[var(--ds-shadow-lg)] focus:outline-none',
                  side === 'right' ? 'right-0 border-l' : 'left-0 border-r',
                  className
                )}
              >
                <div className="mb-4 flex items-start justify-between gap-3 shrink-0">
                  <div>
                    <Dialog.Title className="text-base font-semibold text-[var(--ds-text-primary)]">{title}</Dialog.Title>
                    {description ? (
                      <Dialog.Description className="mt-1 text-xs text-[var(--ds-text-secondary)]">
                        {description}
                      </Dialog.Description>
                    ) : null}
                  </div>
                  <Dialog.Close
                    aria-label="Close drawer"
                    className="rounded-[var(--ds-radius-lg)] p-1.5 text-[var(--ds-text-secondary)] transition-colors duration-150 hover:bg-[var(--ds-surface-2)] hover:text-[var(--ds-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]"
                  >
                    <X className="h-4 w-4" aria-hidden="true" />
                  </Dialog.Close>
                </div>
                <div className="flex-1 min-h-0 overflow-y-auto ds-scrollable">{children}</div>
              </motion.div>
            </Dialog.Content>
          </Dialog.Portal>
        ) : null}
      </AnimatePresence>
    </Dialog.Root>
  );
}
