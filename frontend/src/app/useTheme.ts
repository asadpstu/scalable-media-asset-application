import { useCallback, useEffect, useState } from "react";
import { applyTheme, readPreference, resolveTheme, writePreference, type ThemePreference } from "@/shared/lib/preferences";

const THEMES = ["light", "dark", "system"] as const;

/** Theme preference with live OS-theme following when set to "system". */
export function useTheme() {
  const [preference, setPreference] = useState<ThemePreference>(() => readPreference("theme", "system", THEMES));

  useEffect(() => {
    applyTheme(preference);
    if (preference !== "system") return;
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    const onChange = () => applyTheme("system");
    media?.addEventListener("change", onChange);
    return () => media?.removeEventListener("change", onChange);
  }, [preference]);

  const toggle = useCallback(() => {
    setPreference((current) => {
      const next: ThemePreference = resolveTheme(current) === "dark" ? "light" : "dark";
      writePreference("theme", next);
      return next;
    });
  }, []);

  return { theme: resolveTheme(preference), toggle };
}
