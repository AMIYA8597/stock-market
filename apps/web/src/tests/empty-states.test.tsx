import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  DashboardEmptyState,
  DataTable,
  EmptyState,
  ListEmptyState,
  SearchEmptyState,
} from "@neuroquant/ui";

describe("Standardized EmptyState primitives", () => {
  it("renders EmptyState with primaryAction, secondaryAction, and dashed/card variants", () => {
    const onPrimary = vi.fn();
    const { container } = render(
      <EmptyState
        variant="dashed"
        title="No alerts yet"
        description="Set a threshold to track breakouts."
        primaryAction={{ label: "Create alert", onClick: onPrimary }}
        secondaryAction={<a href="/markets">Browse markets</a>}
      />
    );

    expect(container.firstElementChild).toHaveClass("border-dashed");
    expect(screen.getByText("No alerts yet")).toBeInTheDocument();
    expect(screen.getByText("Set a threshold to track breakouts.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create alert" }));
    expect(onPrimary).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("link", { name: "Browse markets" })).toHaveAttribute(
      "href",
      "/markets"
    );
  });

  it("renders SearchEmptyState with query title and working clear CTA", () => {
    const onClear = vi.fn();
    render(<SearchEmptyState query="ZZZ" onClear={onClear} clearLabel="Reset filter" />);

    expect(screen.getByText('No results for "ZZZ"')).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reset filter" }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it("renders ListEmptyState and DashboardEmptyState presets cleanly", () => {
    render(
      <>
        <ListEmptyState title="Empty list" description="Items appear here." />
        <DashboardEmptyState
          title="No analytics yet"
          description="Connect data to populate charts."
        />
      </>
    );

    expect(screen.getByText("Empty list")).toBeInTheDocument();
    expect(screen.getByText("No analytics yet")).toBeInTheDocument();
  });

  it("renders standardized EmptyState by default inside empty DataTable", () => {
    render(
      <DataTable
        rowKey="id"
        columns={[{ key: "name", label: "Name" }]}
        data={[]}
      />
    );

    expect(screen.getByText("No data available")).toBeInTheDocument();
    expect(
      screen.getByText("There are no records to display right now.")
    ).toBeInTheDocument();
  });
});
