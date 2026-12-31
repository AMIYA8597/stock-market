import React from 'react';
import { cn } from "../lib/utils";

const Input = React.forwardRef<
  HTMLInputElement,
  React.InputHTMLAttributes<HTMLInputElement>
>(({ className, type, ...props }, ref) => (
  <input
    type={type}
    className={cn(
      'flex h-10 w-full rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-3 py-2',
      'text-sm text-[var(--ds-text-primary)] placeholder:text-[var(--ds-text-muted)]',
      'transition-[border-color,box-shadow,background-color] duration-150 ease-out',
      'hover:border-[var(--ds-border-strong)]',
      'focus-visible:border-[var(--ds-color-primary-300)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-400)]/25',
      'aria-[invalid=true]:border-[var(--ds-color-danger-500)] aria-[invalid=true]:focus-visible:ring-[var(--ds-color-danger-500)]/25',
      'disabled:cursor-not-allowed disabled:opacity-50',
      className
    )}
    ref={ref}
    {...props}
  />
));
Input.displayName = 'Input';

export { Input };
