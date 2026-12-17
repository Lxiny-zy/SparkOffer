import { useCallback, useEffect, useSyncExternalStore } from "react";
import { safeStorageGet, safeStorageSet } from "@/lib/utils";

export type ThemeMode = "light" | "dark";

const THEME_STORAGE_KEY = "theme";
const THEME_CHANGE_EVENT = "sparkoffer:theme-change";

let memoryFallbackTheme: ThemeMode | null = null;

function readThemeSnapshot(): ThemeMode {
  const saved = safeStorageGet(THEME_STORAGE_KEY);
  if (saved === "light" || saved === "dark") {
    return saved;
  }
  if (typeof document !== "undefined") {
    return !document.documentElement.classList.contains("dark") ? "light" : "dark";
  }
  return memoryFallbackTheme ?? "dark";
}

function getServerSnapshot(): ThemeMode {
  return "dark";
}

function subscribeTheme(onStoreChange: () => void): () => void {
  if (typeof window === "undefined") {
    return () => {};
  }

  const handleCustom = () => {
    onStoreChange();
  };

  const handleStorage = (event: StorageEvent) => {
    if (event.key !== null && event.key !== THEME_STORAGE_KEY) {
      return;
    }
    if (event.newValue === "light" || event.newValue === "dark") {
      memoryFallbackTheme = event.newValue;
      if (typeof document !== "undefined") {
        document.documentElement.classList.toggle("dark", event.newValue === "dark");
      }
    }
    onStoreChange();
  };

  window.addEventListener(THEME_CHANGE_EVENT, handleCustom);
  window.addEventListener("storage", handleStorage);
  return () => {
    window.removeEventListener(THEME_CHANGE_EVENT, handleCustom);
    window.removeEventListener("storage", handleStorage);
  };
}

/**
 * Shared theme hook synchronizing `html.dark`, `localStorage["theme"]`, and
 * live mounted components across public pages and the signed-in app shell,
 * even when browser storage is restricted or blocked.
 */
export function useTheme(): readonly [
  ThemeMode,
  (value: ThemeMode | ((prev: ThemeMode) => ThemeMode)) => void,
] {
  const theme = useSyncExternalStore(subscribeTheme, readThemeSnapshot, getServerSnapshot);

  useEffect(() => {
    memoryFallbackTheme = theme;
    if (typeof document !== "undefined") {
      document.documentElement.classList.toggle("dark", theme === "dark");
    }
    safeStorageSet(THEME_STORAGE_KEY, theme);
  }, [theme]);

  const setTheme = useCallback((value: ThemeMode | ((prev: ThemeMode) => ThemeMode)) => {
    const current = readThemeSnapshot();
    const resolved = typeof value === "function" ? value(current) : value;
    const next: ThemeMode = resolved === "light" ? "light" : "dark";
    memoryFallbackTheme = next;
    if (typeof document !== "undefined") {
      document.documentElement.classList.toggle("dark", next === "dark");
    }
    safeStorageSet(THEME_STORAGE_KEY, next);
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent<ThemeMode>(THEME_CHANGE_EVENT, { detail: next }));
    }
  }, []);

  return [theme, setTheme] as const;
}
