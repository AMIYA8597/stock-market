"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  DEFAULT_DEBOUNCE_DELAY,
  debounce,
  type DebouncedFunction,
} from "./debounce";

/**
 * Return a debounced copy of *value* that only updates after *delay* ms of
 * inactivity. Pending timers are cleared on every change and on unmount.
 */
export function useDebounce<T>(
  value: T,
  delay: number = DEFAULT_DEBOUNCE_DELAY,
): T {
  const [debouncedValue, setDebouncedValue] = useState<T>(value);

  useEffect(() => {
    if (delay <= 0) {
      setDebouncedValue(value);
      return;
    }
    const timer = setTimeout(() => {
      setDebouncedValue(value);
    }, delay);

    return () => clearTimeout(timer);
  }, [value, delay]);

  return debouncedValue;
}

/**
 * Return a stable debounced wrapper around *callback* with ``cancel()`` and
 * ``flush()`` controls. Always invokes the latest *callback* without resetting
 * the active timer when *callback* identity changes, and cancels on unmount.
 */
export function useDebouncedCallback<Args extends unknown[]>(
  callback: (...args: Args) => void,
  delay: number = DEFAULT_DEBOUNCE_DELAY,
): DebouncedFunction<Args> {
  const callbackRef = useRef(callback);
  callbackRef.current = callback;

  const debounced = useMemo(
    () => debounce((...args: Args) => callbackRef.current(...args), delay),
    [delay],
  );

  useEffect(() => {
    return () => {
      debounced.cancel();
    };
  }, [debounced]);

  return debounced;
}
