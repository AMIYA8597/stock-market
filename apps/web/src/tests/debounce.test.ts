import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_DEBOUNCE_DELAY,
  debounce,
  useDebounce,
  useDebouncedCallback,
} from "@neuroquant/ui";

describe("debounce utility", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("coalesces rapid calls and invokes once with the latest args", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 300);

    debounced("r");
    debounced("re");
    debounced("rel");
    debounced("reliance");

    expect(fn).not.toHaveBeenCalled();

    vi.advanceTimersByTime(299);
    expect(fn).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn).toHaveBeenCalledWith("reliance");
  });

  it("supports cancel() and flush()", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, DEFAULT_DEBOUNCE_DELAY);

    debounced("draft");
    debounced.cancel();
    vi.advanceTimersByTime(500);
    expect(fn).not.toHaveBeenCalled();

    debounced("final");
    debounced.flush();
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn).toHaveBeenCalledWith("final");

    vi.advanceTimersByTime(500);
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("executes synchronously when delay <= 0", () => {
    const fn = vi.fn();
    const debounced = debounce(fn, 0);

    debounced("now");
    expect(fn).toHaveBeenCalledTimes(1);
    expect(fn).toHaveBeenCalledWith("now");
  });
});

describe("useDebounce hook", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("delays updating value until inactivity period elapses", () => {
    const { result, rerender } = renderHook(
      ({ value, delay }) => useDebounce(value, delay),
      { initialProps: { value: "", delay: 300 } },
    );

    expect(result.current).toBe("");

    rerender({ value: "t", delay: 300 });
    vi.advanceTimersByTime(100);
    rerender({ value: "tc", delay: 300 });
    vi.advanceTimersByTime(100);
    rerender({ value: "tcs", delay: 300 });

    expect(result.current).toBe("");

    vi.advanceTimersByTime(299);
    expect(result.current).toBe("");

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current).toBe("tcs");
  });

  it("updates immediately when delay <= 0", () => {
    const { result, rerender } = renderHook(
      ({ value }) => useDebounce(value, 0),
      { initialProps: { value: "a" } },
    );

    rerender({ value: "b" });
    expect(result.current).toBe("b");
  });
});

describe("useDebouncedCallback hook", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps latest callback without resetting timer and cancels on unmount", () => {
    const first = vi.fn();
    const second = vi.fn();

    const { result, rerender, unmount } = renderHook(
      ({ cb }) => useDebouncedCallback(cb, 300),
      { initialProps: { cb: first } },
    );

    const stableRef = result.current;
    act(() => {
      result.current("infy");
    });

    vi.advanceTimersByTime(150);
    rerender({ cb: second });
    expect(result.current).toBe(stableRef);

    vi.advanceTimersByTime(150);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledWith("infy");

    act(() => {
      result.current("canceled");
    });
    unmount();
    vi.advanceTimersByTime(500);
    expect(second).toHaveBeenCalledTimes(1);
  });
});
