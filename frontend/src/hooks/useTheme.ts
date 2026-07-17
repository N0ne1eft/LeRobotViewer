import { useEffect, useState } from "react";

export type ThemePreference = "system" | "dark" | "light";

const nextTheme: Record<ThemePreference, ThemePreference> = {
  system: "dark",
  dark: "light",
  light: "system",
};

export function useTheme() {
  const [theme, setTheme] = useState<ThemePreference>(() => {
    const saved = localStorage.getItem("lerobot-viewer-theme");
    return saved === "dark" || saved === "light" ? saved : "system";
  });

  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      const dark = theme === "dark" || (theme === "system" && media.matches);
      document.documentElement.classList.toggle("dark", dark);
      document.documentElement.dataset.theme = dark ? "dark" : "light";
      document.documentElement.style.colorScheme = dark ? "dark" : "light";
    };
    apply();
    media.addEventListener("change", apply);
    localStorage.setItem("lerobot-viewer-theme", theme);
    return () => media.removeEventListener("change", apply);
  }, [theme]);

  return {
    theme,
    cycleTheme: () => setTheme((current) => nextTheme[current]),
  };
}
