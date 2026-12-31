import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  Skeleton,
  SkeletonAvatar,
  SkeletonCard,
  SkeletonChart,
  SkeletonDashboard,
  SkeletonList,
  SkeletonPageHeader,
  SkeletonStat,
  SkeletonTable,
  SkeletonText,
} from "@neuroquant/ui";
import { AuthGuard } from "@/components/auth/AuthGuard";

vi.mock("@/i18n/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/dashboard",
}));

vi.mock("@/hooks/useAuth", () => ({
  useAuth: () => ({
    isAuthenticated: false,
    isLoading: true,
    user: null,
    error: null,
  }),
}));

describe("Shared Skeleton primitives", () => {
  it("renders shimmer by default and pulse when requested", () => {
    const { container } = render(
      <>
        <Skeleton data-testid="shimmer" />
        <Skeleton data-testid="pulse" variant="pulse" />
      </>
    );

    expect(screen.getByTestId("shimmer")).toHaveClass("nq-shimmer");
    expect(screen.getByTestId("shimmer")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByTestId("pulse")).toHaveClass("motion-safe:animate-pulse");
    expect(container.querySelectorAll(".animate-spin")).toHaveLength(0);
  });

  it("renders SkeletonText with expected line count and shorter last line", () => {
    const { container } = render(<SkeletonText lines={4} />);
    const lines = container.querySelectorAll(".nq-shimmer");
    expect(lines).toHaveLength(4);
    expect(lines[3]).toHaveClass("w-2/3");
  });

  it("renders SkeletonAvatar in sm, md, and lg sizes", () => {
    const { container } = render(
      <>
        <SkeletonAvatar size="sm" />
        <SkeletonAvatar size="md" />
        <SkeletonAvatar size="lg" />
      </>
    );
    const avatars = container.querySelectorAll(".rounded-full");
    expect(avatars).toHaveLength(3);
    expect(avatars[0]).toHaveClass("h-8", "w-8");
    expect(avatars[1]).toHaveClass("h-10", "w-10");
    expect(avatars[2]).toHaveClass("h-12", "w-12");
  });

  it("renders accessible SkeletonList, SkeletonChart, SkeletonTable, and SkeletonDashboard", () => {
    render(
      <>
        <SkeletonList rows={3} withAvatar label="Loading alerts" />
        <SkeletonChart bars={6} label="Loading price chart" />
        <SkeletonTable rows={3} columns={4} label="Loading positions" />
        <SkeletonStat />
        <SkeletonCard lines={2} />
        <SkeletonPageHeader />
        <SkeletonDashboard statCount={2} label="Loading workspace" />
      </>
    );

    expect(screen.getByRole("status", { name: "Loading alerts" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Loading price chart" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Loading positions" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Loading workspace" })).toBeInTheDocument();
  });
});

describe("AuthGuard skeleton loading state", () => {
  it("renders a structural SkeletonDashboard instead of a spinner while auth loads", () => {
    const { container } = render(
      <AuthGuard>
        <div>Protected content</div>
      </AuthGuard>
    );

    expect(screen.getByRole("status", { name: "Loading session" })).toBeInTheDocument();
    expect(container.querySelector(".animate-spin")).toBeNull();
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
  });
});
