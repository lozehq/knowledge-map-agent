// src/state/settings.jsx — UI preferences (theme/accent/density/font)
//
// Storage: localStorage 'ui-settings' (per PRD). Unlike auth, these are
// preferences worth keeping across browser restarts, so localStorage is right.
//
// On every change we mirror the value to data-* attributes on
// document.documentElement so the CSS in tokens.css can react via
// `[data-theme="..."]` and `[data-accent="..."]` selectors.

import { createContext, useContext, useEffect, useState, useCallback } from 'react';

const SETTINGS_KEY = 'ui-settings';

const DEFAULTS = {
  theme: 'light',           // 'light' | 'dark' | 'midnight'
  accent: 'indigo',         // 'violet' | 'indigo' | 'copper'
  density: 'comfortable',   // 'compact' | 'comfortable'
  font: 'inter',            // 'inter' | 'system' | 'brand'
};

const FONT_STACKS = {
  inter:  "'Inter', 'Noto Sans SC', system-ui, -apple-system, sans-serif",
  system: 'system-ui, -apple-system, "Segoe UI", "PingFang SC", sans-serif',
  brand:  "'ShanHai GuSong', 'Songti SC', 'Source Han Serif SC', serif",
};

function readStored() {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return { ...DEFAULTS, ...parsed }; // merge so missing keys fall back
  } catch {
    return null;
  }
}

const SettingsContext = createContext(null);

export function SettingsProvider({ children }) {
  const [settings, setSettings] = useState(() => readStored() || DEFAULTS);

  // Apply settings to <html> + persist on every change.
  useEffect(() => {
    const html = document.documentElement;
    html.setAttribute('data-theme', settings.theme);
    html.setAttribute('data-accent', settings.accent);
    html.setAttribute('data-density', settings.density);
    html.style.setProperty('--font-sans', FONT_STACKS[settings.font] || FONT_STACKS.inter);
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
    } catch { /* private mode, swallow */ }
  }, [settings]);

  const update = useCallback((patch) => {
    setSettings((s) => ({ ...s, ...patch }));
  }, []);

  const reset = useCallback(() => setSettings(DEFAULTS), []);

  const value = { ...settings, update, reset };
  return <SettingsContext.Provider value={value}>{children}</SettingsContext.Provider>;
}

export function useSettings() {
  const ctx = useContext(SettingsContext);
  if (!ctx) throw new Error('useSettings must be used inside <SettingsProvider>');
  return ctx;
}
