import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, fetchApi, marketApi } from "@/lib/api-client";
import { shouldRetryQuery } from "@/lib/providers";
import { useToastStore } from "@/stores/toast-store";
import { useUIStore } from "@/stores/ui-store";
import { ToastViewport } from "@/modules/notifications/ToastViewport";
import { CommandPalette } from "@/components/layout/command-palette";

const mockPush = vi.fn();

vi.mock("@/i18n/navigation", () => ({
  useRouter: () => ({ push: mockPush }),
  usePathname: () => "/dashboard",
  Link: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>{children}</a>
  ),
}));

vi.mock("@/hooks/useSignalAlerts", () => ({
  useSignalAlerts: () => ({ latestAlert: null }),
}));

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({
    auth: {
      getSession: async () => ({ data: { session: null } }),
    },
  }),
}));

describe("fetchApi cancellation vs timeout", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("throws AbortError instead of 408 when caller signal is already aborted", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const controller = new AbortController();
    controller.abort();

    await expect(
      fetchApi("/market/search?q=INFY", { signal: controller.signal })
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("preserves caller AbortError during in-flight request", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init?: RequestInit) => {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            const err = new Error("Aborted");
            err.name = "AbortError";
            reject(err);
          });
        });
      })
    );

    const controller = new AbortController();
    const promise = fetchApi("/market/search?q=TCS", { signal: controller.signal });
    controller.abort();

    await expect(promise).rejects.toMatchObject({ name: "AbortError" });
  });
});

describe("React Query retry policy", () => {
  it("does not retry client errors (400/401/403/404) or AbortError", () => {
    expect(shouldRetryQuery(0, new ApiError(400, "Bad Request", {}))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError(401, "Unauthorized", {}))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError(403, "Forbidden", {}))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError(404, "Not Found", {}))).toBe(false);

    const abortErr = new Error("Aborted");
    abortErr.name = "AbortError";
    expect(shouldRetryQuery(0, abortErr)).toBe(false);
  });

  it("retries transient statuses (408, 429, 500, 503) up to 2 attempts", () => {
    expect(shouldRetryQuery(0, new ApiError(408, "Timeout", {}))).toBe(true);
    expect(shouldRetryQuery(0, new ApiError(429, "Too Many Requests", {}))).toBe(true);
    expect(shouldRetryQuery(1, new ApiError(503, "Service Unavailable", {}))).toBe(true);
    expect(shouldRetryQuery(2, new ApiError(503, "Service Unavailable", {}))).toBe(false);
  });
});

describe("useToastStore and ToastViewport", () => {
  beforeEach(() => {
    useToastStore.getState().clearToasts();
  });

  it("caps stacked toasts at 5 and renders accessible roles and actions", async () => {
    const actionSpy = vi.fn();
    render(<ToastViewport />);

    act(() => {
      for (let i = 1; i <= 7; i += 1) {
        useToastStore.getState().pushToast({
          title: `Toast ${i}`,
          tone: i === 7 ? "error" : "info",
          duration: 0,
          action: i === 7 ? { label: "Retry", onClick: actionSpy } : undefined,
        });
      }
    });

    expect(useToastStore.getState().toasts).toHaveLength(5);
    expect(screen.queryByText("Toast 1")).not.toBeInTheDocument();
    expect(screen.queryByText("Toast 2")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Toast 7");

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(actionSpy).toHaveBeenCalledTimes(1);
    expect(useToastStore.getState().toasts).toHaveLength(4);
    await waitFor(() => {
      expect(screen.queryByText("Toast 7")).not.toBeInTheDocument();
    });
  });
});

describe("useUIStore persistence", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.classList.remove("dark", "light");
  });

  it("persists sidebarCollapsed and syncs theme class", () => {
    useUIStore.getState().setSidebarCollapsed(true);
    expect(window.localStorage.getItem("nq-sidebar-collapsed")).toBe("1");

    useUIStore.getState().setThemeMode("light");
    expect(document.documentElement.classList.contains("light")).toBe(true);
    expect(window.localStorage.getItem("nq-theme")).toBe("light");
  });
});

describe("CommandPalette accessibility, loading, error retry, and routing", () => {
  beforeEach(() => {
    mockPush.mockClear();
    act(() => {
      useUIStore.getState().openCommandPalette();
    });
  });

  afterEach(() => {
    act(() => {
      useUIStore.getState().closeCommandPalette();
    });
    vi.restoreAllMocks();
  });

  it("routes Open Terminal shortcut to /terminal", () => {
    render(<CommandPalette />);
    expect(screen.getByRole("dialog", { name: "Command palette" })).toBeInTheDocument();
    expect(screen.getByRole("combobox")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("option", { name: /Open Terminal/i }));
    expect(mockPush).toHaveBeenCalledWith("/terminal");
  });

  it("displays search error state and lets user retry", async () => {
    const searchSpy = vi
      .spyOn(marketApi, "search")
      .mockRejectedValueOnce(new Error("Search service offline"))
      .mockResolvedValueOnce({
        query: "RELIANCE",
        total_matched: 1,
        results: [
          {
            ticker: "RELIANCE",
            name: "Reliance Industries",
            exchange: "NSE",
            asset_type: "STOCK",
          },
        ],
      });

    render(<CommandPalette />);
    const input = screen.getByRole("combobox");
    fireEvent.change(input, { target: { value: "RELIANCE" } });

    await waitFor(
      () => {
        expect(screen.getByRole("alert")).toHaveTextContent("Search service offline");
      },
      { timeout: 2000 }
    );

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(
      () => {
        expect(screen.getByRole("option", { name: /Reliance Industries/i })).toBeInTheDocument();
      },
      { timeout: 2000 }
    );
    expect(searchSpy).toHaveBeenCalledTimes(2);
  });
});
