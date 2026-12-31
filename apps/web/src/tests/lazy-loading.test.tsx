import "@testing-library/jest-dom/vitest";
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Avatar, LazyImage, LazyInView } from "@neuroquant/ui";

class MockIntersectionObserver {
  static instances: MockIntersectionObserver[] = [];
  callback: IntersectionObserverCallback;
  disconnected = false;
  observed: Element[] = [];

  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    MockIntersectionObserver.instances.push(this);
  }

  observe(el: Element): void {
    this.observed.push(el);
  }

  disconnect(): void {
    this.disconnected = true;
  }

  unobserve(): void {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }

  trigger(isIntersecting: boolean): void {
    const entry = { isIntersecting } as IntersectionObserverEntry;
    this.callback([entry], this as unknown as IntersectionObserver);
  }
}

describe("LazyImage and Avatar", () => {
  afterEach(() => {
    MockIntersectionObserver.instances = [];
    vi.unstubAllGlobals();
  });

  it("enforces loading=lazy and decoding=async by default", () => {
    render(<LazyImage src="/chart.png" alt="Chart preview" />);
    const img = screen.getByRole("img", { name: "Chart preview" });
    expect(img).toHaveAttribute("loading", "lazy");
    expect(img).toHaveAttribute("decoding", "async");
    expect(img).toHaveAttribute("src", "/chart.png");
  });

  it("supports priority opt-out for above-the-fold LCP images", () => {
    render(<LazyImage src="/hero.png" alt="Hero" priority />);
    const img = screen.getByRole("img", { name: "Hero" });
    expect(img).toHaveAttribute("loading", "eager");
    expect(img).toHaveAttribute("decoding", "sync");
  });

  it("defers src assignment when observe=true until intersecting", () => {
    vi.stubGlobal("IntersectionObserver", MockIntersectionObserver);
    render(<LazyImage src="/offscreen.png" alt="Offscreen" observe />);
    const img = screen.getByRole("img", { name: "Offscreen" });
    expect(img).not.toHaveAttribute("src");

    act(() => {
      MockIntersectionObserver.instances[0]?.trigger(true);
    });
    expect(img).toHaveAttribute("src", "/offscreen.png");
  });

  it("renders a <picture> WebP source with fallback img when webpSrc is provided", () => {
    render(
      <LazyImage src="/banner.png" webpSrc="/banner.webp" alt="Banner" />,
    );
    const img = screen.getByRole("img", { name: "Banner" });
    expect(img).toHaveAttribute("src", "/banner.png");
    expect(img).toHaveAttribute("loading", "lazy");
    const picture = img.parentElement;
    expect(picture?.tagName).toBe("PICTURE");
    const source = picture?.querySelector("source");
    expect(source).toHaveAttribute("srcset", "/banner.webp");
    expect(source).toHaveAttribute("type", "image/webp");
  });

  it("defaults Avatar fallback rendering cleanly", () => {
    render(<Avatar fallback="NQ" />);
    expect(screen.getByText("NQ")).toBeInTheDocument();
  });
});

describe("LazyInView", () => {
  afterEach(() => {
    MockIntersectionObserver.instances = [];
    vi.unstubAllGlobals();
  });

  it("defers mounting children until intersecting and disconnects on once=true", () => {
    vi.stubGlobal("IntersectionObserver", MockIntersectionObserver);
    render(
      <LazyInView minHeight={200} fallback={<div data-testid="placeholder" />}>
        <div data-testid="heavy-chart">Chart</div>
      </LazyInView>,
    );

    expect(screen.getByTestId("placeholder")).toBeInTheDocument();
    expect(screen.queryByTestId("heavy-chart")).not.toBeInTheDocument();

    const observer = MockIntersectionObserver.instances[0];
    expect(observer).toBeDefined();

    act(() => {
      observer?.trigger(true);
    });

    expect(screen.getByTestId("heavy-chart")).toBeInTheDocument();
    expect(observer?.disconnected).toBe(true);
  });

  it("renders immediately when IntersectionObserver is unavailable", () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    render(
      <LazyInView fallback={<div data-testid="placeholder" />}>
        <div data-testid="heavy-chart">Fallback Chart</div>
      </LazyInView>,
    );

    expect(screen.getByTestId("heavy-chart")).toBeInTheDocument();
  });
});
