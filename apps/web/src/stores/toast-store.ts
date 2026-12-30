import { create } from 'zustand';

export type ToastTone = 'success' | 'error' | 'warning' | 'info';

export interface ToastAction {
  label: string;
  onClick: () => void;
}

export interface ToastItem {
  id: string;
  title: string;
  message?: string;
  tone: ToastTone;
  action?: ToastAction;
}

const MAX_TOASTS = 5;
const DEFAULT_DURATION_MS = 4000;
const toastTimers = new Map<string, ReturnType<typeof setTimeout>>();

function createToastId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `toast-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
}

function clearToastTimer(id: string) {
  const existing = toastTimers.get(id);
  if (existing !== undefined) {
    clearTimeout(existing);
    toastTimers.delete(id);
  }
}

interface ToastStore {
  toasts: ToastItem[];
  pushToast: (item: Omit<ToastItem, 'id'> & { duration?: number }) => string;
  removeToast: (id: string) => void;
  clearToasts: () => void;
  addToast: (params: {
    id: string;
    title: string;
    description: string;
    variant: 'success' | 'destructive' | 'warning' | 'default' | 'info';
    duration?: number;
    action?: ToastAction;
  }) => void;
}

export const useToastStore = create<ToastStore>((set, get) => ({
  toasts: [],
  pushToast: ({ duration = DEFAULT_DURATION_MS, ...item }) => {
    const id = createToastId();
    set((state) => {
      const next = [...state.toasts, { ...item, id }];
      if (next.length > MAX_TOASTS) {
        const dropped = next.splice(0, next.length - MAX_TOASTS);
        for (const t of dropped) clearToastTimer(t.id);
      }
      return { toasts: next };
    });

    if (duration > 0) {
      const timer = setTimeout(() => {
        get().removeToast(id);
      }, duration);
      toastTimers.set(id, timer);
    }

    return id;
  },
  removeToast: (id) => {
    clearToastTimer(id);
    set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) }));
  },
  clearToasts: () => {
    for (const timer of toastTimers.values()) {
      clearTimeout(timer);
    }
    toastTimers.clear();
    set({ toasts: [] });
  },
  addToast: (params) => {
    const exists = get().toasts.some((t) => t.id === params.id);
    if (exists) return;

    const tone: ToastTone =
      params.variant === 'success'
        ? 'success'
        : params.variant === 'destructive'
          ? 'error'
          : params.variant === 'warning'
            ? 'warning'
            : 'info';

    const newItem: ToastItem = {
      id: params.id,
      title: params.title,
      message: params.description,
      tone,
      action: params.action,
    };

    set((state) => {
      const next = [...state.toasts, newItem];
      if (next.length > MAX_TOASTS) {
        const dropped = next.splice(0, next.length - MAX_TOASTS);
        for (const t of dropped) clearToastTimer(t.id);
      }
      return { toasts: next };
    });

    const duration = params.duration ?? DEFAULT_DURATION_MS;
    if (duration > 0) {
      const timer = setTimeout(() => {
        get().removeToast(params.id);
      }, duration);
      toastTimers.set(params.id, timer);
    }
  },
}));
