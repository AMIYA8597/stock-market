"use client";

import { useEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";
import { cn } from "../lib/utils";

const THEME_STORAGE_KEY = "nq-theme";

export interface DarkModeToggleProps {
  className?: string;
  onChange?: (mode: "dark" | "light") => void;
}

export default function DarkModeToggle({ className, onChange }: DarkModeToggleProps = {}) {
  const [mode, setMode] = useState<"dark" | "light">("dark");

  useEffect(() => {
    const stored =
      window.localStorage.getItem(THEME_STORAGE_KEY) ??
      window.localStorage.getItem("theme");
    if (stored === "light" || stored === "dark") {
      setMode(stored);
      return;
    }
    const prefersLight =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-color-scheme: light)").matches;
    setMode(prefersLight ? "light" : "dark");
  }, []);

  const handleToggle = () => {
    const next: "dark" | "light" = mode === "dark" ? "light" : "dark";
    setMode(next);
    const root = document.documentElement;
    root.classList.remove("dark", "light");
    root.classList.add(next);
    root.setAttribute("data-theme", next);
    root.style.setProperty("color-scheme", next);
    window.localStorage.setItem(THEME_STORAGE_KEY, next);
    onChange?.(next);
  };

  return (
    <button
      type="button"
      onClick={handleToggle}
      aria-label={mode === "dark" ? "Switch to light mode" : "Switch to dark mode"}
      aria-pressed={mode === "dark"}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-2.5 py-1.5 text-xs font-medium text-[var(--ds-text-primary)] transition-colors duration-150 hover:border-[var(--ds-border-strong)] hover:bg-[var(--ds-surface-3)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ds-color-primary-300)]",
        className
      )}
    >
      {mode === "dark" ? (
        <>
          <Sun className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Light</span>
        </>
      ) : (
        <>
          <Moon className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Dark</span>
        </>
      )}
    </button>
  );
}
