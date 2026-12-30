import React from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@neuroquant/ui';
import { cn } from '@neuroquant/ui';

export interface ChartCardProps {
  title: string;
  subtitle?: string;
  className?: string;
  contentClassName?: string;
  /** Reserve vertical space for async chart bodies to prevent CLS. */
  minHeight?: number | string;
  children: React.ReactNode;
}

export function ChartCard({
  title,
  subtitle,
  className,
  contentClassName,
  minHeight,
  children,
}: ChartCardProps): JSX.Element {
  const contentStyle: React.CSSProperties | undefined =
    minHeight !== undefined
      ? { minHeight: typeof minHeight === 'number' ? `${minHeight}px` : minHeight }
      : undefined;

  return (
    <Card className={cn('min-w-0', className)}>
      <CardHeader>
        <CardTitle className="text-sm font-medium text-[var(--nq-text-secondary)]">{title}</CardTitle>
        {subtitle ? <p className="text-xs text-[var(--nq-text-tertiary)]">{subtitle}</p> : null}
      </CardHeader>
      <CardContent className={cn('min-w-0', contentClassName)} style={contentStyle}>
        {children}
      </CardContent>
    </Card>
  );
}
