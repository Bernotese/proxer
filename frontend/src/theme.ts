import { useEffect, useState, useSyncExternalStore } from 'react'

/** Colour mode. It follows the system until the user picks one; the choice is stored per browser. */
export type Theme = 'light' | 'dark'
const KEY = 'proxer.theme'

const stored = (): Theme | null => {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'dark' ? v : null
  } catch { return null }
}
const DARK = '(prefers-color-scheme: dark)'
const system = (): Theme => (window.matchMedia?.(DARK).matches ? 'dark' : 'light')

/** Without a choice <html> carries no data-theme and the CSS follows the system (light-dark()). */
export const applyTheme = (choice: Theme | null = stored()) => {
  const root = document.documentElement
  if (choice) root.setAttribute('data-theme', choice)
  else root.removeAttribute('data-theme')
}

/** The mode shown now and a toggle. Toggling back to what the system asks for forgets the choice. */
export function useTheme(): [Theme, () => void] {
  const [choice, setChoice] = useState<Theme | null>(stored)
  const [sys, setSys] = useState<Theme>(system)
  useEffect(() => {
    const mq = window.matchMedia?.(DARK)
    if (!mq) return
    const on = () => setSys(system())
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  const theme = choice ?? sys
  const toggle = () => {
    const next: Theme = theme === 'dark' ? 'light' : 'dark'
    const c = next === sys ? null : next
    try { if (c) localStorage.setItem(KEY, c); else localStorage.removeItem(KEY) } catch { /* private mode */ }
    applyTheme(c)
    setChoice(c)
  }
  return [theme, toggle]
}

const watch = (changed: () => void) => {
  const mq = window.matchMedia?.(DARK), seen = new MutationObserver(changed)
  mq?.addEventListener('change', changed)
  seen.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  return () => { mq?.removeEventListener('change', changed); seen.disconnect() }
}
/** The mode the page is in, whoever switched it: for pictures, which cannot follow light-dark(). */
export const useMode = (): Theme => useSyncExternalStore(watch, () => (document.documentElement.getAttribute('data-theme') as Theme | null) ?? system())
