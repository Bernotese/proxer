import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Me } from '../types'
import HistoryPage from './HistoryPage'

const asked = vi.hoisted(() => [] as string[])
vi.mock('../api', () => ({
  api: {
    history: async () => { asked.push('history'); return [] }, historyPending: async () => [],
    audit: async () => { asked.push('audit'); return { entries: [], more: false, actors: [] } },
  },
}))

let root: Root, box: HTMLElement
const show = async (side: 'changes' | 'audit', me: Partial<Me> | null) => {
  await act(async () => root.render(<MeContext.Provider value={me as Me | null}><HistoryPage side={side} /></MeContext.Provider>))
  await act(async () => { await new Promise((r) => setTimeout(r, 5)) })
}
const sides = () => [...box.querySelectorAll<HTMLButtonElement>('.page-head .segmented button')]
const pressed = () => sides().find((b) => b.getAttribute('aria-pressed') === 'true')?.textContent

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  asked.length = 0
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('opens each address on its side, and the switch leads to the other one', async () => {
  await show('changes', { admin: true })
  expect([box.querySelectorAll('h1').length, box.querySelector('h1')!.textContent, pressed()]).toEqual([1, 'History', 'Changes'])
  expect(asked).toEqual(['history'])
  await act(async () => sides()[1].click())
  expect(window.location.hash).toBe('#/audit')
  await show('audit', { admin: true })
  expect(pressed()).toBe('Audit log')
  expect(asked).toEqual(['history', 'audit'])
  await act(async () => sides()[0].click())
  expect(window.location.hash).toBe('#/history')
})

it('shows the commits at both addresses to somebody who is no admin, without a switch', async () => {
  await show('audit', { admin: false })
  expect(sides()).toEqual([])
  expect(asked).toEqual(['history'])
})

it('asks for nothing at the address of the audit log until it is known who is logged in', async () => {
  await show('audit', null)
  expect(asked).toEqual([])
})
