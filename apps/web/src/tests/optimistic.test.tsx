import "@testing-library/jest-dom/vitest";
import React from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createOptimisticId,
  isOptimisticId,
  optimisticPrepend,
  optimisticRemoveById,
  optimisticUpdateById,
  runOptimistic,
} from "@neuroquant/ui";
import { adminApi, notificationsApi } from "@/lib/api-client";
import { ADMIN_USERS_QUERY_KEY, useUpdateUserRoleMutation } from "@/hooks/queries/useAdmin";
import { NOTIFICATIONS_QUERY_KEY, useMarkNotificationReadMutation } from "@/hooks/queries/useNotifications";

function makeWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

describe("optimistic utilities", () => {
  it("generates and detects temporary optimistic IDs", () => {
    const id = createOptimisticId("alert");
    expect(isOptimisticId(id)).toBe(true);
    expect(isOptimisticId("server-123")).toBe(false);
  });

  it("immutably prepends, updates, and removes list items", () => {
    const base = [
      { id: "1", label: "First", active: true },
      { id: "2", label: "Second", active: false },
    ];

    const prepended = optimisticPrepend(base, { id: "0", label: "Zero", active: true });
    expect(prepended).toHaveLength(3);
    expect(prepended[0]?.id).toBe("0");
    expect(base).toHaveLength(2);

    const patched = optimisticUpdateById(base, "1", { active: false });
    expect(patched[0]?.active).toBe(false);
    expect(base[0]?.active).toBe(true);

    const fnUpdated = optimisticUpdateById(base, "2", (item) => ({
      ...item,
      label: `${item.label}!`,
    }));
    expect(fnUpdated[1]?.label).toBe("Second!");

    const removed = optimisticRemoveById(base, "1");
    expect(removed).toEqual([{ id: "2", label: "Second", active: false }]);
    expect(base).toHaveLength(2);
  });

  it("applies immediately before commit resolves and confirms on success", async () => {
    let items = [{ id: "1", status: "active" }];
    let resolveCommit!: (value: { ok: boolean }) => void;
    const onSuccess = vi.fn();
    const rollback = vi.fn();

    const commitPromise = new Promise<{ ok: boolean }>((resolve) => {
      resolveCommit = resolve;
    });

    const outcomePromise = runOptimistic({
      snapshot: () => [...items],
      apply: () => {
        items = optimisticUpdateById(items, "1", { status: "paused" });
      },
      commit: () => commitPromise,
      rollback,
      onSuccess,
    });

    // Applied synchronously before server responds
    expect(items[0]?.status).toBe("paused");

    resolveCommit({ ok: true });
    const outcome = await outcomePromise;
    expect(outcome).toEqual({ ok: true, data: { ok: true } });
    expect(rollback).not.toHaveBeenCalled();
    expect(onSuccess).toHaveBeenCalledWith({ ok: true }, [{ id: "1", status: "active" }]);
  });

  it("rolls back exact snapshot and calls onError when server rejects", async () => {
    let items = [
      { id: "1", status: "active" },
      { id: "2", status: "active" },
    ];
    const serverError = new Error("503 Service Unavailable");
    const onError = vi.fn();

    const outcome = await runOptimistic({
      snapshot: () => [...items],
      apply: () => {
        items = optimisticRemoveById(items, "1");
        expect(items).toHaveLength(1);
      },
      commit: () => Promise.reject(serverError),
      rollback: (previous) => {
        items = previous;
      },
      onError,
    });

    expect(outcome).toEqual({ ok: false, error: serverError });
    expect(items).toEqual([
      { id: "1", status: "active" },
      { id: "2", status: "active" },
    ]);
    expect(onError).toHaveBeenCalledWith(serverError, items);
  });
});

describe("React Query optimistic mutations", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("optimistically updates admin user role and rolls back on failure", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const initial = [
      { id: "u1", email: "a@example.com", full_name: "Alice", role: "USER", is_active: true },
    ];
    client.setQueryData(ADMIN_USERS_QUERY_KEY, initial);

    let rejectMutation!: (err: Error) => void;
    vi.spyOn(adminApi, "updateUserRole").mockImplementation(
      () =>
        new Promise((_resolve, reject) => {
          rejectMutation = reject;
        })
    );

    const { result } = renderHook(() => useUpdateUserRoleMutation(), {
      wrapper: makeWrapper(client),
    });

    act(() => {
      result.current.mutate({ userId: "u1", role: "ADMIN" });
    });

    await waitFor(() => {
      const cached = client.getQueryData<typeof initial>(ADMIN_USERS_QUERY_KEY);
      expect(cached?.[0]?.role).toBe("ADMIN");
    });

    act(() => {
      rejectMutation(new Error("Forbidden"));
    });

    await waitFor(() => {
      const cached = client.getQueryData<typeof initial>(ADMIN_USERS_QUERY_KEY);
      expect(cached?.[0]?.role).toBe("USER");
    });
  });

  it("optimistically marks notification read and rolls back on failure", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const initial = {
      items: [
        {
          id: "n1",
          title: "Signal Alert",
          message: "RELIANCE crossed threshold",
          level: "info",
          is_read: false,
          created_at: new Date().toISOString(),
        },
      ],
    };
    client.setQueryData(NOTIFICATIONS_QUERY_KEY, initial);

    let rejectMutation!: (err: Error) => void;
    vi.spyOn(notificationsApi, "markRead").mockImplementation(
      () =>
        new Promise((_resolve, reject) => {
          rejectMutation = reject;
        })
    );

    const { result } = renderHook(() => useMarkNotificationReadMutation(), {
      wrapper: makeWrapper(client),
    });

    act(() => {
      result.current.mutate("n1");
    });

    await waitFor(() => {
      const cached = client.getQueryData<typeof initial>(NOTIFICATIONS_QUERY_KEY);
      expect(cached?.items[0]?.is_read).toBe(true);
    });

    act(() => {
      rejectMutation(new Error("Network failure"));
    });

    await waitFor(() => {
      const cached = client.getQueryData<typeof initial>(NOTIFICATIONS_QUERY_KEY);
      expect(cached?.items[0]?.is_read).toBe(false);
    });
  });
});
