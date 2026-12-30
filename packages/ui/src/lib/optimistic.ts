const OPTIMISTIC_PREFIX = "optimistic:";

export interface OptimisticOptions<TResult, TSnapshot> {
  /** Capture the current state before applying the optimistic update. */
  snapshot: () => TSnapshot;
  /** Apply the optimistic change immediately in the UI. */
  apply: (previous: TSnapshot) => void;
  /** Perform the authoritative server mutation. */
  commit: () => Promise<TResult>;
  /** Restore state when the server mutation fails. */
  rollback: (previous: TSnapshot, error: unknown) => void;
  /** Optional hook invoked after server confirmation. */
  onSuccess?: (result: TResult, previous: TSnapshot) => void;
  /** Optional hook invoked after rollback on failure (e.g. show error toast). */
  onError?: (error: unknown, previous: TSnapshot) => void;
}

export type OptimisticOutcome<TResult> =
  | { ok: true; data: TResult }
  | { ok: false; error: unknown };

/**
 * Execute a state mutation optimistically with guaranteed snapshot rollback
 * if the server request rejects.
 */
export async function runOptimistic<TResult, TSnapshot>({
  snapshot,
  apply,
  commit,
  rollback,
  onSuccess,
  onError,
}: OptimisticOptions<TResult, TSnapshot>): Promise<OptimisticOutcome<TResult>> {
  const previous = snapshot();
  apply(previous);

  try {
    const data = await commit();
    onSuccess?.(data, previous);
    return { ok: true, data };
  } catch (error) {
    rollback(previous, error);
    onError?.(error, previous);
    return { ok: false, error };
  }
}

/** Generate a temporary client-only ID for optimistically inserted records. */
export function createOptimisticId(scope = "item"): string {
  const suffix =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
  return `${OPTIMISTIC_PREFIX}${scope}:${suffix}`;
}

/** Return true when an identifier belongs to an unconfirmed optimistic record. */
export function isOptimisticId(id: string): boolean {
  return id.startsWith(OPTIMISTIC_PREFIX);
}

/** Immutably prepend an item to a list. */
export function optimisticPrepend<T>(items: readonly T[], item: T): T[] {
  return [item, ...items];
}

/** Immutably update the matching item by ``id`` with a partial patch or updater. */
export function optimisticUpdateById<T extends { id: string }>(
  items: readonly T[],
  id: string,
  updater: Partial<T> | ((item: T) => T),
): T[] {
  return items.map((item) => {
    if (item.id !== id) return item;
    return typeof updater === "function" ? updater(item) : { ...item, ...updater };
  });
}

/** Immutably remove the matching item by ``id``. */
export function optimisticRemoveById<T extends { id: string }>(
  items: readonly T[],
  id: string,
): T[] {
  return items.filter((item) => item.id !== id);
}
