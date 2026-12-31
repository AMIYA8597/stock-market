import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  Badge,
  Button,
  DarkModeToggle,
  DataTable,
  EmptyState,
  ErrorBoundary,
  ErrorState,
  LoadingState,
  RangeSlider,
  Sparkline,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Tooltip,
  formatCompact,
  formatPercent,
  formatPrice,
  formatVolume,
} from "@neuroquant/ui";

describe("format utilities non-finite safety", () => {
  it("returns em-dash instead of NaN or Infinity", () => {
    expect(formatPrice(Number.NaN)).toBe("—");
    expect(formatPrice(Number.POSITIVE_INFINITY)).toBe("—");
    expect(formatCompact(Number.NaN)).toBe("—");
    expect(formatPercent(Number.NEGATIVE_INFINITY)).toBe("—");
    expect(formatVolume(Number.NaN)).toBe("—");
  });

  it("formats valid numeric values as expected", () => {
    expect(formatPrice(1234.5)).toBe("₹1,234.50");
    expect(formatPercent(2.5)).toBe("+2.50%");
    expect(formatPercent(-1.25)).toBe("-1.25%");
  });
});

describe("Button, Badge, and State primitives", () => {
  it("marks loading Button as disabled and aria-busy with inline span spinner", () => {
    render(<Button isLoading>Submitting</Button>);
    const btn = screen.getByRole("button", { name: "Submitting" });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute("aria-busy", "true");
    expect(btn.querySelector("div")).toBeNull();
  });

  it("renders Badge as an inline span", () => {
    const { container } = render(<Badge variant="accent">AI</Badge>);
    expect(container.firstElementChild?.tagName).toBe("SPAN");
  });

  it("renders accessible EmptyState, ErrorState, and LoadingState", () => {
    const onRetry = vi.fn();
    render(
      <>
        <EmptyState title="No alerts" description="Create an alert to get started." />
        <ErrorState message="Network timeout" onRetry={onRetry} />
        <LoadingState message="Fetching positions..." />
      </>
    );

    expect(screen.getByText("No alerts")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Network timeout");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("Fetching positions...");
  });
});

describe("Tabs accessibility and keyboard navigation", () => {
  it("wires ARIA roles and supports ArrowRight/ArrowLeft/Home/End keys", () => {
    const onValueChange = vi.fn();
    render(
      <Tabs defaultValue="one" onValueChange={onValueChange}>
        <TabsList>
          <TabsTrigger value="one">One</TabsTrigger>
          <TabsTrigger value="two">Two</TabsTrigger>
          <TabsTrigger value="three">Three</TabsTrigger>
        </TabsList>
        <TabsContent value="one">Panel One</TabsContent>
        <TabsContent value="two">Panel Two</TabsContent>
        <TabsContent value="three">Panel Three</TabsContent>
      </Tabs>
    );

    const tabOne = screen.getByRole("tab", { name: "One" });
    const tabTwo = screen.getByRole("tab", { name: "Two" });
    const tabThree = screen.getByRole("tab", { name: "Three" });

    expect(tabOne).toHaveAttribute("aria-selected", "true");
    expect(tabOne).toHaveAttribute("type", "button");
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Panel One");

    tabOne.focus();
    fireEvent.keyDown(tabOne, { key: "ArrowRight" });
    expect(tabTwo).toHaveFocus();
    expect(tabTwo).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Panel Two");
    expect(onValueChange).toHaveBeenLastCalledWith("two");

    fireEvent.keyDown(tabTwo, { key: "End" });
    expect(tabThree).toHaveFocus();
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Panel Three");

    fireEvent.keyDown(tabThree, { key: "Home" });
    expect(tabOne).toHaveFocus();
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Panel One");
  });
});

describe("DataTable resilience and keyboard access", () => {
  it("renders 0 and false values, sets aria-sort, and supports keyboard row selection", () => {
    const onSort = vi.fn();
    const onRowClick = vi.fn();
    render(
      <DataTable
        rowKey="id"
        sortBy="pnl"
        sortOrder="desc"
        onSort={onSort}
        onRowClick={onRowClick}
        columns={[
          { key: "symbol", label: "Symbol", sortable: true },
          { key: "pnl", label: "PnL", sortable: true, align: "right" },
          { key: "active", label: "Active" },
        ]}
        data={[{ id: "1", symbol: "RELIANCE", pnl: 0, active: false }]}
      />
    );

    expect(screen.getByText("0")).toBeInTheDocument();
    expect(screen.getByText("false")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /PnL/i })).toHaveAttribute(
      "aria-sort",
      "descending"
    );

    const sortBtn = screen.getByRole("button", { name: /Symbol/i });
    expect(sortBtn).toHaveAttribute("type", "button");
    fireEvent.click(sortBtn);
    expect(onSort).toHaveBeenCalledWith("symbol");

    const row = screen.getByText("RELIANCE").closest("tr")!;
    fireEvent.keyDown(row, { key: "Enter" });
    expect(onRowClick).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(row, { key: " " });
    expect(onRowClick).toHaveBeenCalledTimes(2);
  });
});

describe("ErrorBoundary resetKeys recovery", () => {
  function ThrowingChild({ shouldThrow }: { shouldThrow: boolean }) {
    if (shouldThrow) {
      throw new Error("Boom");
    }
    return <div>Healthy child</div>;
  }

  it("auto-resets when resetKeys change", () => {
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      const { rerender } = render(
        <ErrorBoundary resetKeys={["/a"]} compact title="Panel error">
          <ThrowingChild shouldThrow />
        </ErrorBoundary>
      );

      expect(screen.getByRole("alert")).toHaveTextContent("Panel error");
      expect(screen.getByRole("alert")).toHaveTextContent("Boom");

      rerender(
        <ErrorBoundary resetKeys={["/b"]} compact title="Panel error">
          <ThrowingChild shouldThrow={false} />
        </ErrorBoundary>
      );

      expect(screen.getByText("Healthy child")).toBeInTheDocument();
    } finally {
      consoleSpy.mockRestore();
    }
  });
});

describe("RangeSlider, Sparkline, Tooltip, and DarkModeToggle", () => {
  afterEach(() => {
    document.documentElement.classList.remove("dark", "light");
    window.localStorage.clear();
  });

  it("clamps dual RangeSlider handles so min never exceeds max", () => {
    const onChange = vi.fn();
    render(
      <RangeSlider min={0} max={100} value={[20, 60]} onChange={onChange} />
    );

    const minSlider = screen.getByLabelText("Minimum value");
    fireEvent.change(minSlider, { target: { value: "80" } });
    expect(onChange).toHaveBeenCalledWith([60, 60]);

    const maxSlider = screen.getByLabelText("Maximum value");
    fireEvent.change(maxSlider, { target: { value: "10" } });
    expect(onChange).toHaveBeenCalledWith([20, 20]);
  });

  it("filters NaN points in Sparkline and hides empty tooltips", () => {
    const { container } = render(
      <Sparkline data={[10, Number.NaN, 15, 20]} label="Price trend" />
    );
    expect(screen.getByRole("img", { name: "Price trend" })).toBeInTheDocument();
    expect(container.querySelector("polyline")?.getAttribute("points")).not.toContain("NaN");

    const { container: empty } = render(<Sparkline data={[10, Number.NaN]} />);
    expect(empty.firstChild).toBeNull();

    render(
      <Tooltip content="">
        <button type="button">Plain</button>
      </Tooltip>
    );
    expect(screen.getByRole("button", { name: "Plain" })).toBeInTheDocument();
  });

  it("toggles dark/light classes and persists theme in localStorage", () => {
    window.localStorage.setItem("nq-theme", "dark");
    render(<DarkModeToggle />);
    const btn = screen.getByRole("button", { name: /Switch to light mode/i });
    fireEvent.click(btn);
    expect(document.documentElement.classList.contains("light")).toBe(true);
    expect(window.localStorage.getItem("nq-theme")).toBe("light");
  });
});
