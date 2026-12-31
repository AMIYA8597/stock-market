"use client";

import { useEffect } from "react";
import { useUIStore } from "@/stores/ui-store";

export function ThemeSync(): null {
  const setThemeMode = useUIStore((state) => state.setThemeMode);
  const setSidebarCollapsed = useUIStore((state) => state.setSidebarCollapsed);

  useEffect(() => {
    try {
      const storedTheme = window.localStorage.getItem("nq-theme");
      setThemeMode(storedTheme === "light" ? "light" : "dark");

      const storedCollapsed = window.localStorage.getItem("nq-sidebar-collapsed");
      if (storedCollapsed === "1") {
        setSidebarCollapsed(true);
      }
    } catch {
      setThemeMode("dark");
    }
  }, [setThemeMode, setSidebarCollapsed]);

  return null;
}
