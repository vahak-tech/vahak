import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark" | "system";
const KEY = "vahak-theme";
const watchers = new Set<() => void>();
const query = () => window.matchMedia("(prefers-color-scheme: dark)");

export function savedTheme(): Theme {
  try {
    const value = window.localStorage.getItem(KEY);
    if (value === "light" || value === "dark") return value;
  } catch {
    // storage can be blocked; the page then follows the system
  }
  return "system";
}

let current: Theme = "system";

export const isDark = (theme: Theme) => theme === "dark" || (theme === "system" && query().matches);

export function applyTheme(theme: Theme) {
  current = theme;
  const dark = isDark(theme);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
  watchers.forEach((w) => w());
}

export function setTheme(theme: Theme) {
  try {
    if (theme === "system") window.localStorage.removeItem(KEY);
    else window.localStorage.setItem(KEY, theme);
  } catch {
    // a blocked store only means the choice is not remembered
  }
  applyTheme(theme);
}

/** Starts once: follows the system while the choice is "system", and other tabs' changes. */
export function startTheme() {
  applyTheme(savedTheme());
  query().addEventListener("change", () => current === "system" && applyTheme("system"));
  window.addEventListener("storage", (e) => e.key === KEY && applyTheme(savedTheme()));
}

const subscribe = (callback: () => void) => {
  watchers.add(callback);
  return () => void watchers.delete(callback);
};

/** The choice and what is on screen right now. */
export function useTheme() {
  const theme = useSyncExternalStore(subscribe, () => current);
  return { theme, dark: isDark(theme) };
}
