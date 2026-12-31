import { create } from "zustand";

const SIDEBAR_STORAGE_KEY = "nq-sidebar-collapsed";
const THEME_STORAGE_KEY = "nq-theme";

function applyThemeToDocument(mode: "dark" | "light") {
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, mode);
    } catch {
      // Ignore storage quota / privacy mode errors
    }
  }
  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.classList.remove("dark", "light");
    root.classList.add(mode);
    root.style.colorScheme = mode;
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) {
      themeMeta.setAttribute("content", mode === "light" ? "#f4f7fb" : "#07090F");
    }
  }
}

function persistSidebarCollapsed(collapsed: boolean) {
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "1" : "0");
    } catch {
      // Ignore storage errors
    }
  }
}

interface UIStore {
  sidebarCollapsed: boolean;
  mobileSidebarOpen: boolean;
  commandPaletteOpen: boolean;
  themeMode: "dark" | "light";
  toggleSidebar: () => void;
  setSidebarCollapsed: (collapsed: boolean) => void;
  openMobileSidebar: () => void;
  closeMobileSidebar: () => void;
  toggleMobileSidebar: () => void;
  openCommandPalette: () => void;
  closeCommandPalette: () => void;
  setThemeMode: (mode: "dark" | "light") => void;
  toggleThemeMode: () => void;
}

export const useUIStore = create<UIStore>((set) => ({
  sidebarCollapsed: false,
  mobileSidebarOpen: false,
  commandPaletteOpen: false,
  themeMode: "dark",
  toggleSidebar: () =>
    set((s) => {
      const next = !s.sidebarCollapsed;
      persistSidebarCollapsed(next);
      return { sidebarCollapsed: next };
    }),
  setSidebarCollapsed: (collapsed) => {
    persistSidebarCollapsed(collapsed);
    set({ sidebarCollapsed: collapsed });
  },
  openMobileSidebar: () => set({ mobileSidebarOpen: true }),
  closeMobileSidebar: () => set({ mobileSidebarOpen: false }),
  toggleMobileSidebar: () => set((s) => ({ mobileSidebarOpen: !s.mobileSidebarOpen })),
  openCommandPalette: () => set({ commandPaletteOpen: true }),
  closeCommandPalette: () => set({ commandPaletteOpen: false }),
  setThemeMode: (mode) => {
    applyThemeToDocument(mode);
    set({ themeMode: mode });
  },
  toggleThemeMode: () =>
    set((state) => {
      const next = state.themeMode === "dark" ? "light" : "dark";
      applyThemeToDocument(next);
      return { themeMode: next };
    }),
}));
