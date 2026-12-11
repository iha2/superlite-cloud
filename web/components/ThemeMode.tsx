"use client";

import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useState } from "react";
import { Theme } from "@astryxdesign/core/theme";
import { themes, defaultThemeSlug } from "../astryx-themes";

export type Mode = "light" | "dark" | "system";
export const THEME_KEY = "slc-theme";

const isMode = (v: unknown): v is Mode => v === "light" || v === "dark" || v === "system";

// useLayoutEffect warns on the server; it runs before first paint on the client.
const useIsoLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

const Ctx = createContext<{ mode: Mode; setMode: (m: Mode) => void }>({
  mode: "system",
  setMode: () => {},
});

/** Holds the Light / Dark / System choice (localStorage `slc-theme`) and renders the Astryx Theme. */
export function ThemeModeProvider({ children }: { children: React.ReactNode }) {
  const [mode, setModeState] = useState<Mode>("system");

  // Read the stored choice before first paint (state starts at "system" so SSR and hydration match).
  useIsoLayoutEffect(() => {
    try {
      const v = window.localStorage.getItem(THEME_KEY);
      if (isMode(v)) setModeState(v);
    } catch {
      /* storage unavailable: stay on system */
    }
  }, []);

  const setMode = useCallback((m: Mode) => {
    setModeState(m);
    try {
      window.localStorage.setItem(THEME_KEY, m);
    } catch {
      /* ignore */
    }
  }, []);

  return (
    <Ctx.Provider value={{ mode, setMode }}>
      <Theme theme={themes[defaultThemeSlug]} mode={mode}>
        {children}
      </Theme>
    </Ctx.Provider>
  );
}

export function useThemeMode() {
  return useContext(Ctx);
}
