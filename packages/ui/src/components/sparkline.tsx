"use client";

import * as React from "react";
import { cn } from "../lib/utils";

export interface SparklineProps {
  data: number[];
  width?: number;
  height?: number;
  strokeWidth?: number;
  positive?: boolean;
  className?: string;
  label?: string;
}

export function Sparkline({
  data,
  width = 80,
  height = 24,
  strokeWidth = 1.5,
  positive,
  className,
  label,
}: SparklineProps) {
  const gradientId = React.useId();
  const validData = data.filter((v) => Number.isFinite(v));
  if (validData.length < 2) return null;

  const isUp = positive ?? validData[validData.length - 1]! >= validData[0]!;
  const min = Math.min(...validData);
  const max = Math.max(...validData);
  const range = max - min || 1;
  const padding = 1;

  const points = validData.map((val, i) => {
    const x = padding + (i / (validData.length - 1)) * (width - 2 * padding);
    const y = padding + (1 - (val - min) / range) * (height - 2 * padding);
    return `${x},${y}`;
  });

  const polylinePoints = points.join(" ");

  const firstPoint = points[0]!;
  const lastPoint = points[points.length - 1]!;
  const fillPath = `M${firstPoint} ${points.map((p) => `L${p}`).join(" ")} L${lastPoint.split(",")[0]},${height} L${firstPoint.split(",")[0]},${height} Z`;

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      className={cn("overflow-visible", className)}
    >
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop
            offset="0%"
            stopColor={isUp ? "var(--nq-bull)" : "var(--nq-bear)"}
            stopOpacity="0.2"
          />
          <stop
            offset="100%"
            stopColor={isUp ? "var(--nq-bull)" : "var(--nq-bear)"}
            stopOpacity="0"
          />
        </linearGradient>
      </defs>
      <path d={fillPath} fill={`url(#${gradientId})`} />
      <polyline
        points={polylinePoints}
        fill="none"
        stroke={isUp ? "var(--nq-bull)" : "var(--nq-bear)"}
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
