import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AiState } from '../types'
import AiCard from './AiCard'

const OFF: AiState = { enabled: false, machine: null, old_machine: null, state: 'off', error: '', step: '', run: null, blocked: null }
const at = vi.hoisted(() => ({ on: 0, state: {} as object }))
vi.mock('../api', () => ({ api: {
  ai: () => Promise.resolve(at.state),
  aiSwitch: () => Promise.resolve({}),
  aiOn: () => { at.on++; return Promise.resolve({ ...at.state, enabled: true, machine: null, state: 'starting', step: 'Downloading the model, 12 %' }) },
} }))

let root: Root, host: HTMLElement
const show = (state: Partial<AiState>, admin = true) => { at.state = { ...OFF, ...state }; return act(async () => root.render(<AiCard admin={admin} />)) }
const button = (text: string) => Array.from(host.querySelectorAll('button')).find((b) => b.textContent === text)

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  at.on = 0
  host = document.createElement('div'); document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove() })

describe('AiCard', () => {
  it('has one button and nothing to choose, and shows how far it is', async () => {
    await show({})
    expect(host.querySelectorAll('select, input, details')).toHaveLength(0)
    await act(async () => button('Switch on')!.click())
    expect(at.on).toBe(1)
    expect(host.textContent).toContain('Downloading the model, 12 %')
  })

  it('names the command when the container is too small', async () => {
    await show({ blocked: { text: 'Too little memory:', command: 'pct set 120 --memory 3072' } })
    expect(host.querySelector('pre')!.textContent).toBe('pct set 120 --memory 3072')
    expect(button('Switch on')!.disabled).toBe(true)
  })

  it('offers the move from the container of 0.33, and then only says that it can go', async () => {
    await show({ enabled: true, state: 'ready', machine: 'proxer-ai' })
    await act(async () => button('Move into Proxer')!.click())
    expect(at.on).toBe(1)
    await act(async () => root.unmount())
    root = createRoot(host)
    await show({ enabled: true, state: 'ready', old_machine: 'proxer-ai' })
    expect(button('Move into Proxer')).toBeUndefined()
    expect(host.querySelector('a[href="#/vms/proxer-ai"]')).toBeTruthy()
    expect(host.textContent).toContain('not needed any more')
  })

  it('gives somebody who is no admin no button', async () => {
    await show({}, false)
    expect(host.querySelectorAll('button')).toHaveLength(0)
  })
})
