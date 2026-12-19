import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { applyTheme, useTheme, type Theme } from './theme'

let root: Root
let shown: Theme
let toggle: () => void
function Probe() {
  [shown, toggle] = useTheme()
  return null
}
const systemIs = (dark: boolean) => vi.stubGlobal('matchMedia', () => ({ matches: dark, addEventListener: () => {}, removeEventListener: () => {} }))
const mount = () => act(async () => root.render(<Probe />))

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  root = createRoot(document.createElement('div'))
})
afterEach(async () => { await act(async () => root.unmount()); vi.unstubAllGlobals() })

describe('useTheme', () => {
  it('follows the system until a choice is made', async () => {
    systemIs(true)
    await mount()
    expect(shown).toBe('dark')
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
  })

  it('stores the choice and forgets it when it matches the system again', async () => {
    systemIs(false)
    await mount()
    await act(async () => toggle())
    expect(shown).toBe('dark')
    expect(localStorage.getItem('proxer.theme')).toBe('dark')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    await act(async () => toggle())
    expect(shown).toBe('light')
    expect(localStorage.getItem('proxer.theme')).toBeNull()
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
  })

  it('applies a stored choice before the app renders', () => {
    localStorage.setItem('proxer.theme', 'light')
    applyTheme()
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
  })
})
