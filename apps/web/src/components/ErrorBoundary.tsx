"use client";

import React, { type ReactNode } from 'react';
import { ErrorBoundary as DesignSystemErrorBoundary } from '@neuroquant/ui';

type Props = {
  children: ReactNode;
  resetKeys?: ReadonlyArray<unknown>;
  title?: string;
  compact?: boolean;
};

export default function ErrorBoundary({ children, resetKeys, title, compact }: Props) {
  return (
    <DesignSystemErrorBoundary resetKeys={resetKeys} title={title} compact={compact}>
      {children}
    </DesignSystemErrorBoundary>
  );
}
