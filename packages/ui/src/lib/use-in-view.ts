"use client";

import { useEffect, useRef, useState, type RefObject } from "react";

export interface UseInViewOptions {
  /** Root margin passed to IntersectionObserver (default preloads 200px ahead). */
  rootMargin?: string;
  /** Visibility threshold between 0 and 1. */
  threshold?: number | number[];
  /** Keep inView true after the first intersection (default true). */
  once?: boolean;
}

/**
 * Observe whether an element is inside (or near) the viewport using
 * IntersectionObserver. Falls back to ``true`` when IntersectionObserver is
 * unavailable so content is never permanently hidden.
 */
export function useInView<T extends Element = HTMLDivElement>(
  options: UseInViewOptions = {},
): { ref: RefObject<T>; inView: boolean } {
  const { rootMargin = "200px 0px", threshold = 0, once = true } = options;
  const ref = useRef<T>(null);
  const [inView, setInView] = useState(false);

  useEffect(() => {
    const node = ref.current;
    if (!node) return;

    if (typeof IntersectionObserver === "undefined") {
      setInView(true);
      return;
    }

    if (once && inView) return;

    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (!entry) return;
        if (entry.isIntersecting) {
          setInView(true);
          if (once) {
            observer.disconnect();
          }
        } else if (!once) {
          setInView(false);
        }
      },
      { rootMargin, threshold },
    );

    observer.observe(node);
    return () => observer.disconnect();
  }, [rootMargin, threshold, once, inView]);

  return { ref, inView };
}
