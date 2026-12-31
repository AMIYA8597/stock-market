import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import TopHoldingsCard from "@/components/dashboard/TopHoldingsCard";
import { contractsApi } from "@/lib/contracts-api";

vi.mock("@/i18n/navigation", () => ({
  Link: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>{children}</a>
  ),
}));

vi.mock("@/hooks/usePriceFeed", () => ({
  usePriceFeed: () => ({ ticks: new Map(), status: "disconnected" }),
}));

describe("TopHoldingsCard regression guards", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders a single SkeletonList with no duplicate raw pulse placeholders while loading", () => {
    vi.spyOn(contractsApi, "getPortfolioHoldings").mockImplementation(
      () => new Promise(() => {})
    );

    const { container } = render(<TopHoldingsCard />);
    expect(screen.getByRole("status", { name: "Loading top holdings" })).toBeInTheDocument();
    expect(container.querySelectorAll(".animate-pulse")).toHaveLength(0);
  });

  it("renders ListEmptyState with Open Terminal CTA when holdings are empty", async () => {
    vi.spyOn(contractsApi, "getPortfolioHoldings").mockResolvedValue({
      holdings: [],
      total_value: 0,
      total_unrealized_pnl: 0,
    } as Awaited<ReturnType<typeof contractsApi.getPortfolioHoldings>>);

    render(<TopHoldingsCard />);
    await waitFor(() => {
      expect(screen.getByText("No holdings yet")).toBeInTheDocument();
    });
    expect(screen.getByRole("link", { name: "Open Terminal" })).toHaveAttribute(
      "href",
      "/terminal"
    );
  });

  it("reserves border-l-2 border-transparent and tabular-nums on loaded holdings to prevent CLS", async () => {
    vi.spyOn(contractsApi, "getPortfolioHoldings").mockResolvedValue({
      holdings: [
        {
          symbol: "RELIANCE",
          quantity: 10,
          avg_buy_price: 2500,
          ltp: 2600,
          unrealized_pnl: 1000,
        },
      ],
      total_value: 26000,
      total_unrealized_pnl: 1000,
    } as Awaited<ReturnType<typeof contractsApi.getPortfolioHoldings>>);

    render(<TopHoldingsCard />);
    await waitFor(() => {
      expect(screen.getByText("RELIANCE")).toBeInTheDocument();
    });
    const row = screen.getByText("RELIANCE").closest("div")?.parentElement;
    expect(row).toHaveClass("border-l-2", "border-transparent");
    expect(screen.getByText("10 shares")).toHaveClass("tabular-nums");
  });
});
