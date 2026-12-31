import React, { useEffect, useRef } from 'react';
import { createChart, LineSeries, AreaSeries, ColorType } from 'lightweight-charts';
import type { IChartApi, ISeriesApi, Time } from 'lightweight-charts';

export interface LineAreaPoint {
  label: string;
  value: number;
}

interface SimpleLineAreaChartProps {
  data: LineAreaPoint[];
  mode?: 'area' | 'line';
  stroke?: string;
  fill?: string;
  yTickFormatter?: (value: number) => string;
  minHeight?: number;
}

function resolveCanvasColor(el: HTMLElement, value: string, fallback: string): string {
  const trimmed = value.trim();
  const match = /^var\(\s*(--[^,\s)]+)(?:\s*,\s*([^)]+))?\s*\)$/.exec(trimmed);
  if (!match || !match[1]) {
    return trimmed || fallback;
  }
  if (typeof window !== 'undefined' && typeof getComputedStyle === 'function') {
    const resolved = getComputedStyle(el).getPropertyValue(match[1]).trim();
    if (resolved) return resolved;
  }
  return match[2]?.trim() || fallback;
}

export function SimpleLineAreaChart({
  data,
  mode = 'area',
  stroke = 'var(--nq-accent-cyan)',
  fill = 'rgba(0, 212, 245, 0.25)',
  yTickFormatter,
  minHeight = 140,
}: SimpleLineAreaChartProps): JSX.Element {
  const chartContainerRef = useRef<HTMLDivElement>(null);
  const chartInstanceRef = useRef<IChartApi | null>(null);

  useEffect(() => {
    const container = chartContainerRef.current;
    if (!container) return;

    const textColor = resolveCanvasColor(container, 'var(--nq-text-tertiary)', '#8B97A8');
    const resolvedStroke = resolveCanvasColor(container, stroke, '#00D4F5');
    const resolvedFill = resolveCanvasColor(container, fill, 'rgba(0, 212, 245, 0.25)');

    const chart = createChart(container, {
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor,
      },
      grid: {
        vertLines: { color: 'rgba(255,255,255,0.06)' },
        horzLines: { color: 'rgba(255,255,255,0.06)' },
      },
      rightPriceScale: {
        borderVisible: false,
      },
      timeScale: {
        borderVisible: false,
        // Callers only ever supply an ordinal position (see formattedData
        // below), never a real timestamp, so let lightweight-charts' default
        // date/time formatting stay off and print the raw position instead -
        // otherwise it silently renders these indices as fake 1970 dates.
        timeVisible: false,
        tickMarkFormatter: (time: Time) => String(time),
      },
      crosshair: {
        mode: 0,
      }
    });

    chartInstanceRef.current = chart;

    let series: ISeriesApi<'Line'> | ISeriesApi<'Area'>;
    if (mode === 'line') {
      series = chart.addSeries(LineSeries, {
        color: resolvedStroke,
        lineWidth: 2,
      });
    } else {
      series = chart.addSeries(AreaSeries, {
        lineColor: resolvedStroke,
        topColor: resolvedFill,
        bottomColor: 'transparent',
        lineWidth: 2,
      });
    }

    if (yTickFormatter && series.applyOptions) {
      series.applyOptions({
        priceFormat: {
          type: 'custom',
          formatter: yTickFormatter,
        }
      });
    }

    // Callers pass an ordinal `label` (e.g. "1", "2", ...), never a real
    // timestamp, because these series (indicator snapshots, weight-history
    // points, order-flow bars) have no per-point date. The index is used
    // only as a monotonically increasing x-axis position lightweight-charts
    // requires, not as a claim about elapsed time - see tickMarkFormatter
    // above, which prints the raw position instead of formatting it as a date.
    const formattedData = data.map((d, i) => ({
      time: i as Time,
      value: d.value,
    }));

    series.setData(formattedData);
    chart.timeScale().fitContent();

    const handleResize = () => {
      const container = chartContainerRef.current;
      if (container && container.clientWidth > 0) {
        chart.applyOptions({
          width: container.clientWidth,
          ...(container.clientHeight > 0 ? { height: container.clientHeight } : {}),
        });
      }
    };

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined' && chartContainerRef.current) {
      observer = new ResizeObserver(handleResize);
      observer.observe(chartContainerRef.current);
    }
    window.addEventListener('resize', handleResize);

    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', handleResize);
      chart.remove();
    };
  }, [data, mode, stroke, fill, yTickFormatter]);

  return (
    <div
      ref={chartContainerRef}
      style={{ width: '100%', height: '100%', minHeight: `${minHeight}px`, minWidth: 0 }}
    />
  );
}
