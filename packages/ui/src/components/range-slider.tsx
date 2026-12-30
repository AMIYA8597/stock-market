import React from 'react';
import { cn } from "../lib/utils";

export interface RangeSliderProps {
  min: number;
  max: number;
  step?: number;
  value: number | [number, number];
  onChange: (value: number | [number, number]) => void;
  className?: string;
  label?: string;
  minLabel?: string;
  maxLabel?: string;
}

const sliderClass =
  'w-full h-2 rounded-full appearance-none cursor-pointer bg-[var(--ds-surface-3)] accent-[var(--ds-color-primary-400)] transition-opacity focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)] disabled:cursor-not-allowed disabled:opacity-50';

const RangeSlider = React.forwardRef<HTMLDivElement, RangeSliderProps>(
  ({ min, max, step = 1, value, onChange, className, label, minLabel = 'Minimum value', maxLabel = 'Maximum value', ...props }, ref) => {
    const isRange = Array.isArray(value);
    const { id, name, ...inputProps } = props as React.InputHTMLAttributes<HTMLInputElement>;

    return (
      <div ref={ref} className={cn('w-full', className)}>
        {isRange ? (
          <div className="flex gap-4">
            <input
              id={id ? `${id}-min` : undefined}
              name={name ? `${name}-min` : undefined}
              type="range"
              aria-label={minLabel}
              min={min}
              max={max}
              step={step}
              value={value[0]}
              onChange={(e) => {
                const nextMin = Math.min(Number(e.currentTarget.value), value[1]);
                onChange([nextMin, value[1]]);
              }}
              className={sliderClass}
              {...inputProps}
            />
            <input
              id={id ? `${id}-max` : undefined}
              name={name ? `${name}-max` : undefined}
              type="range"
              aria-label={maxLabel}
              min={min}
              max={max}
              step={step}
              value={value[1]}
              onChange={(e) => {
                const nextMax = Math.max(Number(e.currentTarget.value), value[0]);
                onChange([value[0], nextMax]);
              }}
              className={sliderClass}
              {...inputProps}
            />
          </div>
        ) : (
          <input
            id={id}
            name={name}
            type="range"
            aria-label={label}
            min={min}
            max={max}
            step={step}
            value={value}
            onChange={(e) => onChange(Number(e.currentTarget.value))}
            className={sliderClass}
            {...inputProps}
          />
        )}
      </div>
    );
  }
);
RangeSlider.displayName = 'RangeSlider';

export { RangeSlider };
