/**
 * Non-sensitive UI preferences (theme, sidebar state). These are the only
 * values allowed in localStorage; credentials stay in sessionStorage.
 */
export type ThemePreference = "light" | "dark" | "system";

const PREFIX = "smas:pref:";

function store(): Storage | null {
  try {
    // eslint-disable-next-line no-restricted-properties -- UI preferences only, never tokens
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readPreference<T extends string>(key: string, fallback: T, allowed: readonly T[]): T {
  const value = store()?.getItem(PREFIX + key);
  return value && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

export function writePreference(key: string, value: string): void {
  store()?.setItem(PREFIX + key, value);
}

export function resolveTheme(preference: ThemePreference): "light" | "dark" {
  if (preference !== "system") return preference;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function applyTheme(preference: ThemePreference): void {
  document.documentElement.dataset.theme = resolveTheme(preference);
}
