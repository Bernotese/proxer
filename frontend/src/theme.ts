import { useEffect, useState } from 'react'

/** Colour mode: follow the OS, or force light / dark. Stored per browser. */
export type ThemeMode = 'system' | 'light' | 'dark'
const KEY = 'proxer.theme'

const read = (): ThemeMode => {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'dark' ? v : 'system'
  } catch { return 'system' }
}

export const applyTheme = (mode: ThemeMode = read()) => {
  const root = document.documentElement
  if (mode === 'system') root.removeAttribute('data-theme')
  else root.setAttribute('data-theme', mode)
}

export function useTheme(): [ThemeMode, () => void] {
  const [mode, setMode] = useState<ThemeMode>(read)
  useEffect(() => {
    applyTheme(mode)
    try { if (mode === 'system') localStorage.removeItem(KEY); else localStorage.setItem(KEY, mode) } catch { /* private mode */ }
  }, [mode])
  const next = () => setMode((m) => (m === 'system' ? 'light' : m === 'light' ? 'dark' : 'system'))
  return [mode, next]
}
