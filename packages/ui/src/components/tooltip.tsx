"use client";

import React from 'react';
import * as RadixTooltip from '@radix-ui/react-tooltip';
import { cn } from "../lib/utils";

export interface TooltipProps extends Omit<React.HTMLAttributes<HTMLElement>, 'content'> {
  content: React.ReactNode;
  side?: 'top' | 'right' | 'bottom' | 'left';
  delayDuration?: number;
  sideOffset?: number;
}

const Tooltip = React.forwardRef<HTMLElement, TooltipProps>(
  ({ className, content, side = 'top', delayDuration = 200, sideOffset = 6, children, ...props }, ref) => {
    if (content === null || content === undefined || content === '') {
      return <>{children}</>;
    }

    const isInteractiveChild =
      React.isValidElement(children) &&
      typeof children.type === 'string' &&
      (children.type === 'button' || children.type === 'a' || children.type === 'input' || children.type === 'select' || children.type === 'textarea');

    return (
      <RadixTooltip.Provider delayDuration={delayDuration} skipDelayDuration={100}>
        <RadixTooltip.Root>
          <RadixTooltip.Trigger asChild>
            {isInteractiveChild ? (
              children
            ) : (
              <span
                ref={ref as React.Ref<HTMLSpanElement>}
                className="inline-flex"
                {...(props as React.HTMLAttributes<HTMLSpanElement>)}
              >
                {children}
              </span>
            )}
          </RadixTooltip.Trigger>
          <RadixTooltip.Portal>
            <RadixTooltip.Content
              side={side}
              sideOffset={sideOffset}
              collisionPadding={8}
              className={cn(
                'z-50 max-w-xs rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-strong)] px-2.5 py-1.5 text-xs font-medium',
                'bg-[var(--ds-surface-3)] text-[var(--ds-text-primary)] shadow-[var(--ds-shadow-md)] animate-fade-in',
                className
              )}
            >
              {content}
            </RadixTooltip.Content>
          </RadixTooltip.Portal>
        </RadixTooltip.Root>
      </RadixTooltip.Provider>
    );
  }
);
Tooltip.displayName = 'Tooltip';

export { Tooltip };
