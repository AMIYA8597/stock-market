"use client";

import React from "react";
import { cn } from "../lib/utils";
import { useInView, type UseInViewOptions } from "../lib/use-in-view";

export interface LazyInViewProps extends UseInViewOptions {
  children: React.ReactNode;
  fallback?: React.ReactNode;
  className?: string;
  /** Reserve vertical space before the subtree mounts to eliminate CLS. */
  minHeight?: number | string;
  /** Reserve intrinsic aspect ratio (e.g. "16 / 9" or 16 / 9) to prevent layout shifts. */
  aspectRatio?: number | string;
  /** Optional inline style merged with reserved dimension styles. */
  style?: React.CSSProperties;
}

/**
 * Defer mounting heavy off-screen media/chart subtrees until the container
 * approaches the viewport via IntersectionObserver while reserving space to
 * prevent Cumulative Layout Shift (CLS).
 */
export function LazyInView({
  children,
  fallback = null,
  className,
  minHeight,
  aspectRatio,
  style,
  rootMargin = "200px 0px",
  threshold = 0,
  once = true,
}: LazyInViewProps): JSX.Element {
  const { ref, inView } = useInView<HTMLDivElement>({
    rootMargin,
    threshold,
    once,
  });

  const reservedStyle: React.CSSProperties | undefined =
    minHeight !== undefined || aspectRatio !== undefined || style !== undefined
      ? {
          ...(minHeight !== undefined
            ? { minHeight: typeof minHeight === "number" ? `${minHeight}px` : minHeight }
            : {}),
          ...(aspectRatio !== undefined ? { aspectRatio } : {}),
          ...style,
        }
      : undefined;

  return (
    <div ref={ref} className={cn("w-full", className)} style={reservedStyle}>
      {inView ? children : fallback}
    </div>
  );
}

export interface LazyImageProps extends React.ImgHTMLAttributes<HTMLImageElement> {
  /** Optional WebP variant served via `<picture><source type="image/webp" />`. */
  webpSrc?: string;
  /** Mark above-the-fold LCP images eager and high-priority. */
  priority?: boolean;
  /** Defer setting the `src` / `srcSet` attribute until near the viewport. */
  observe?: boolean;
  rootMargin?: string;
  /** Reserve intrinsic aspect ratio (e.g. "16 / 9" or 1.5) to prevent CLS during load. */
  aspectRatio?: number | string;
}

/**
 * Image wrapper enforcing native `loading="lazy"` and `decoding="async"`
 * by default, with optional WebP `<picture>` fallback, IntersectionObserver
 * deferred loading, and explicit aspect-ratio reservation to eliminate CLS.
 */
export function LazyImage({
  src,
  webpSrc,
  alt = "",
  priority = false,
  observe = false,
  rootMargin = "200px 0px",
  aspectRatio,
  loading,
  decoding,
  fetchPriority,
  style,
  width,
  height,
  className,
  ...rest
}: LazyImageProps): JSX.Element {
  const { ref, inView } = useInView<HTMLImageElement>({
    rootMargin,
    once: true,
  });
  const imgNodeRef = React.useRef<HTMLImageElement | null>(null);

  const effectiveLoading = loading ?? (priority ? "eager" : "lazy");
  const effectiveDecoding = decoding ?? (priority ? "sync" : "async");
  const effectiveFetchPriority = fetchPriority ?? (priority ? "high" : undefined);
  const shouldLoad = !observe || priority || inView;
  const effectiveSrc = shouldLoad ? src : undefined;
  const effectiveWebpSrc = shouldLoad ? webpSrc : undefined;

  // React 18 warns on both `fetchpriority` and `fetchPriority` JSX props.
  // Apply the attribute directly on the DOM node to avoid console warnings.
  React.useEffect(() => {
    const node = imgNodeRef.current;
    if (!node) return;
    if (effectiveFetchPriority) {
      node.setAttribute("fetchpriority", effectiveFetchPriority);
    } else {
      node.removeAttribute("fetchpriority");
    }
  }, [effectiveFetchPriority]);

  const setCombinedRef = React.useCallback(
    (node: HTMLImageElement | null) => {
      imgNodeRef.current = node;
      if (observe && !priority) {
        (ref as React.MutableRefObject<HTMLImageElement | null>).current = node;
      }
    },
    [observe, priority, ref],
  );

  const computedStyle: React.CSSProperties | undefined =
    aspectRatio !== undefined || style !== undefined
      ? {
          ...(aspectRatio !== undefined ? { aspectRatio } : {}),
          ...style,
        }
      : undefined;

  const img = (
    <img
      ref={setCombinedRef}
      src={effectiveSrc}
      alt={alt}
      width={width}
      height={height}
      loading={effectiveLoading}
      decoding={effectiveDecoding}
      style={computedStyle}
      className={cn(aspectRatio !== undefined && "w-full h-auto object-cover", className)}
      {...rest}
    />
  );

  if (webpSrc) {
    return (
      <picture className={cn(aspectRatio !== undefined && "block w-full")}>
        {effectiveWebpSrc ? <source srcSet={effectiveWebpSrc} type="image/webp" /> : null}
        {img}
      </picture>
    );
  }

  return img;
}
