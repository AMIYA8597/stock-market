'use client';

import React, { type ReactNode } from 'react';
import { AlertTriangle, RefreshCw } from 'lucide-react';
import { cn } from '../lib/utils';
import { createLogger } from '../lib/logger';
import { Button } from './button';

const uiLogger = createLogger('ErrorBoundary', 'neuroquant-ui');

export interface ErrorBoundaryProps {
  children: ReactNode;
  fallback?: (error: Error, reset: () => void) => ReactNode;
  onError?: (error: Error, errorInfo: React.ErrorInfo) => void;
  /** Automatically reset the error state when any key in this array changes (e.g. pathname or symbol). */
  resetKeys?: ReadonlyArray<unknown>;
  title?: string;
  compact?: boolean;
  className?: string;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

function areResetKeysEqual(
  prev?: ReadonlyArray<unknown>,
  next?: ReadonlyArray<unknown>
): boolean {
  if (prev === next) return true;
  if (!prev || !next || prev.length !== next.length) return false;
  for (let i = 0; i < prev.length; i += 1) {
    if (!Object.is(prev[i], next[i])) return false;
  }
  return true;
}

class ErrorBoundary extends React.Component<ErrorBoundaryProps, State> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    this.props.onError?.(error, errorInfo);
    uiLogger.error('Error caught by boundary', error, {
      componentStack: errorInfo?.componentStack?.slice(0, 600),
    });
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps) {
    if (
      this.state.hasError &&
      !areResetKeysEqual(prevProps.resetKeys, this.props.resetKeys)
    ) {
      this.reset();
    }
  }

  reset = () => {
    this.setState({ hasError: false, error: null });
  };

  render() {
    if (this.state.hasError) {
      if (this.props.fallback) {
        return this.props.fallback(this.state.error!, this.reset);
      }

      const compact = this.props.compact ?? false;
      const title = this.props.title ?? 'Something went wrong';

      return (
        <div
          role="alert"
          className={cn(
            'flex flex-col items-center justify-center gap-4 text-center',
            compact
              ? 'rounded-[var(--ds-radius-xl)] border border-[rgba(221,53,93,0.3)] bg-[var(--ds-surface-1)] p-6'
              : 'min-h-[60vh] bg-[var(--ds-surface-app)] p-6',
            this.props.className
          )}
        >
          <div
            aria-hidden="true"
            className="flex h-11 w-11 items-center justify-center rounded-full bg-[rgba(221,53,93,0.14)] text-[var(--ds-color-danger-500)]"
          >
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div className="max-w-md space-y-1.5">
            <h2 className="text-base font-semibold text-[var(--ds-text-primary)]">{title}</h2>
            <p className="text-sm text-[var(--ds-text-secondary)]">
              {this.state.error?.message || 'An unexpected error occurred while rendering this section.'}
            </p>
          </div>
          <Button type="button" variant="secondary" size="sm" onClick={this.reset}>
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
            Try again
          </Button>
        </div>
      );
    }

    return this.props.children;
  }
}

export { ErrorBoundary };
