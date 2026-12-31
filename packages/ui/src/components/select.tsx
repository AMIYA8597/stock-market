import React from 'react';
import { cn } from "../lib/utils";

const Select = React.forwardRef<
  HTMLSelectElement,
  React.SelectHTMLAttributes<HTMLSelectElement> & { children: React.ReactNode }
>(({ className, children, ...props }, ref) => (
  <select
    ref={ref}
    className={cn(
      'flex h-10 w-full rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-3 py-2',
      'text-sm text-[var(--ds-text-primary)] transition-[border-color,box-shadow,background-color] duration-150 ease-out',
      'hover:border-[var(--ds-border-strong)]',
      'focus-visible:border-[var(--ds-color-primary-300)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-400)]/25',
      'aria-[invalid=true]:border-[var(--ds-color-danger-500)] aria-[invalid=true]:focus-visible:ring-[var(--ds-color-danger-500)]/25',
      'disabled:cursor-not-allowed disabled:opacity-50',
      className
    )}
    {...props}
  >
    {children}
  </select>
));
Select.displayName = 'Select';

export { Select };
