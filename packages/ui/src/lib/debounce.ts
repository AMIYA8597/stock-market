export const DEFAULT_DEBOUNCE_DELAY = 300;

export type DebouncedFunction<Args extends unknown[]> = ((...args: Args) => void) & {
  cancel: () => void;
  flush: () => void;
};

/**
 * Create a trailing-edge debounced wrapper around *fn*.
 *
 * Exposes ``cancel()`` to discard any pending call and ``flush()`` to run a
 * pending call immediately. When *delay* is ``<= 0``, calls execute inline.
 */
export function debounce<Args extends unknown[]>(
  fn: (...args: Args) => void,
  delay: number = DEFAULT_DEBOUNCE_DELAY,
): DebouncedFunction<Args> {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let lastArgs: Args | null = null;

  const cancel = (): void => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    lastArgs = null;
  };

  const flush = (): void => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (lastArgs !== null) {
      const args = lastArgs;
      lastArgs = null;
      fn(...args);
    }
  };

  const debounced = (...args: Args): void => {
    if (delay <= 0) {
      cancel();
      fn(...args);
      return;
    }
    lastArgs = args;
    if (timer !== null) {
      clearTimeout(timer);
    }
    timer = setTimeout(() => {
      timer = null;
      const pending = lastArgs;
      lastArgs = null;
      if (pending !== null) {
        fn(...pending);
      }
    }, delay);
  };

  debounced.cancel = cancel;
  debounced.flush = flush;
  return debounced;
}
