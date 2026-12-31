import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ConfirmDialog, optimisticRemoveById, runOptimistic } from "@neuroquant/ui";

describe("ConfirmDialog", () => {
  it("renders title, description, cancel, and destructive confirm button", async () => {
    const onOpenChange = vi.fn();
    const onConfirm = vi.fn();

    render(
      <ConfirmDialog
        open
        onOpenChange={onOpenChange}
        title="Cancel pending order?"
        description="This will cancel your limit order for RELIANCE."
        confirmLabel="Cancel order"
        cancelLabel="Keep order"
        variant="destructive"
        onConfirm={onConfirm}
      />
    );

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("Cancel pending order?")).toBeInTheDocument();
    expect(
      screen.getByText("This will cancel your limit order for RELIANCE.")
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Cancel order" }));
    await waitFor(() => {
      expect(onConfirm).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByRole("button", { name: "Keep order" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("disables cancel and marks confirm busy while isLoading", () => {
    render(
      <ConfirmDialog
        open
        onOpenChange={vi.fn()}
        title="Reset wallet?"
        confirmLabel="Reset"
        isLoading
        onConfirm={vi.fn()}
      />
    );

    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    const confirmBtn = screen.getByRole("button", { name: "Reset" });
    expect(confirmBtn).toBeDisabled();
    expect(confirmBtn).toHaveAttribute("aria-busy", "true");
  });
});

describe("Concurrent optimistic deletes with item-scoped rollback", () => {
  it("restores only the failed item without resurrecting a concurrently deleted item", async () => {
    type Row = { id: string; name: string };
    let rows: Row[] = [
      { id: "a", name: "Alpha" },
      { id: "b", name: "Beta" },
      { id: "c", name: "Gamma" },
    ];

    let rejectA!: (err: Error) => void;
    let resolveB!: () => void;

    const deleteA = runOptimistic({
      snapshot: () => ({ item: rows[0]!, index: 0 }),
      apply: () => {
        rows = optimisticRemoveById(rows, "a");
      },
      commit: () =>
        new Promise<void>((_res, rej) => {
          rejectA = rej;
        }),
      rollback: ({ item, index }) => {
        if (rows.some((r) => r.id === item.id)) return;
        const next = [...rows];
        next.splice(Math.min(Math.max(0, index), next.length), 0, item);
        rows = next;
      },
    });

    const deleteB = runOptimistic({
      snapshot: () => ({ item: rows.find((r) => r.id === "b")!, index: 1 }),
      apply: () => {
        rows = optimisticRemoveById(rows, "b");
      },
      commit: () =>
        new Promise<void>((res) => {
          resolveB = res;
        }),
      rollback: () => {
        // should not be called
      },
    });

    expect(rows.map((r) => r.id)).toEqual(["c"]);

    resolveB();
    rejectA(new Error("500 Server Error"));

    const [resA, resB] = await Promise.all([deleteA, deleteB]);
    expect(resA.ok).toBe(false);
    expect(resB.ok).toBe(true);
    // Alpha restored at index 0; Beta stays deleted!
    expect(rows.map((r) => r.id)).toEqual(["a", "c"]);
  });
});
