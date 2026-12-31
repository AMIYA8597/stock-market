import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LazyImage, LazyInView } from "@neuroquant/ui";
import { ChartCard } from "@/components/charts/ChartCard";

describe("CLS dimension reservation", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reserves aspectRatio and explicit dimensions on LazyImage", () => {
    render(
      <LazyImage
        src="/chart-preview.png"
        alt="Chart preview"
        width={640}
        height={360}
        aspectRatio="16 / 9"
      />
    );
    const img = screen.getByRole("img", { name: "Chart preview" });
    expect(img).toHaveAttribute("width", "640");
    expect(img).toHaveAttribute("height", "360");
    expect(img).toHaveStyle({ aspectRatio: "16 / 9" });
    expect(img).toHaveClass("w-full", "h-auto", "object-cover");
  });

  it("reserves minHeight and aspectRatio on LazyInView before intersection", () => {
    class MockObserver {
      observe() {}
      disconnect() {}
      unobserve() {}
      takeRecords() {
        return [];
      }
    }
    vi.stubGlobal("IntersectionObserver", MockObserver);

    const { container } = render(
      <LazyInView minHeight={240} aspectRatio="4 / 3" fallback={<span>Loading widget</span>}>
        <div>Loaded widget</div>
      </LazyInView>
    );

    const wrapper = container.firstElementChild as HTMLElement;
    expect(wrapper).toHaveStyle({ minHeight: "240px", aspectRatio: "4 / 3" });
    expect(screen.getByText("Loading widget")).toBeInTheDocument();
  });

  it("reserves minHeight and min-w-0 inside ChartCard for responsive async charts", () => {
    const { container } = render(
      <ChartCard title="Equity Curve" minHeight={280}>
        <div>Chart body</div>
      </ChartCard>
    );

    const card = container.firstElementChild as HTMLElement;
    expect(card).toHaveClass("min-w-0");
    const content = screen.getByText("Chart body").parentElement as HTMLElement;
    expect(content).toHaveClass("min-w-0");
    expect(content).toHaveStyle({ minHeight: "280px" });
  });
});
