// @vitest-environment happy-dom
import { act, type ReactElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import { MeContext } from '../me'
import { useNewRelease, useReleaseWatch } from '../proxerUpdate'
import type { Me, UpdateBreaking, UpdateRun, UpdateStatus } from '../types'
import ProxerUpdate from './ProxerUpdate'

const api = vi.hoisted(() => ({ updateStatus: vi.fn(), updateRun: vi.fn(), startUpdate: vi.fn() }))
const reloadApp = vi.hoisted(() => vi.fn())
vi.mock('../api', () => ({ api, ApiError: class extends Error { status = 409 } }))
vi.mock('../router', () => ({ reloadApp }))
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })

const NONE: UpdateBreaking = { state: 'none', items: [], unread: [], mark: 'm0' }
const SOME: UpdateBreaking = { state: 'some', items: [{ version: '0.24.0', text: 'The <b>old</b> API is gone' }], unread: [], mark: 'm1' }
const status = (breaking = NONE, more: Partial<UpdateStatus> = {}): UpdateStatus => ({
  installed: { version: '0.23.0', commit: null }, source: { kind: 'git', repo: 'github.com/acme/proxer' }, follows: { kind: 'latest', value: null },
  remote: { checked: true, ok: true, at: '2026-12-27T10:00:00Z', error: null, latest: '0.24.0', possible: true },
  target: { version: '0.24.0', state: 'update', detail: '' },
  changes: { available: true, compare_url: null, reason: '', breaking, releases: [
    { version: '0.24.0', name: '', published: null, url: null, notes_available: true, breaking: breaking.items.map((i) => i.text), sections: [{ title: 'New', items: [{ text: 'Before:', item: false }, { text: '<img src=x onerror=alert(1)> faster', item: true }, { text: 'After:', item: false }] }] },
  ] },
  disk: { available: false, volumes: [], needed: 0, basis: '', reason: 'not read' }, rollback: { available: false, points: [], reason: 'not read' },
  host: { available: false, reason: '' }, procedure: { steps: [{ where: 'In the container', command: 'proxer-update', what: 'update' }], docs: '' },
  start: { possible: true, blockers: [] }, ...more,
})
const run = (state: UpdateRun['state'], more: Partial<UpdateRun> = {}): UpdateRun => ({
  state, from: '0.23.0', to: '0.24.0', started: Date.now() / 1000 - 60, finished: null, step: '', error: '', rollback: 'none', point: '', installed: '0.23.0', log: '', ...more,
})
const user = (admin: boolean) => ({ name: 'anna', kind: 'user', role: admin ? 'admin' : 'viewer', scope: admin ? 'admin' : 'read', admin, machines: null }) as unknown as Me

let root: Root, box: HTMLElement
const show = (el: ReactElement, admin = true) => act(async () => root.render(<MeContext.Provider value={user(admin)}>{el}</MeContext.Provider>))
const button = (text: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === text)
const click = (text: string) => act(async () => button(text)!.click())
const dialog = () => document.querySelector('[role=dialog]')

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: false })
  for (const f of [api.updateStatus, api.updateRun, api.startUpdate, reloadApp]) f.mockReset()
  api.updateRun.mockResolvedValue(run('idle', { from: null, to: null }))
  api.updateStatus.mockResolvedValue(status())
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(() => { act(() => root.unmount()); document.body.innerHTML = ''; vi.useRealTimers() })

it('shows what changes, the breaking changes first, and everything from outside as text', async () => {
  api.updateStatus.mockResolvedValue(status(SOME))
  await show(<ProxerUpdate />)
  expect([...box.querySelectorAll('.card h2')].map((h) => h.textContent!.trim()).slice(0, 3)).toEqual(['Update available: Proxer 0.24.0', 'Breaking changes', 'What changes'])
  expect(box.textContent).toContain('The <b>old</b> API is gone')
  expect(box.textContent).toContain('<img src=x onerror=alert(1)> faster')
  expect(box.querySelector('img')).toBeNull()
  expect([...box.querySelectorAll('.release div > *')].map((e) => e.tagName)).toEqual(['H4', 'P', 'UL', 'P'])  // as written
})

it('starts only after a look at the breaking changes, and names what was seen', async () => {
  api.updateStatus.mockResolvedValue(status(SOME))
  api.startUpdate.mockResolvedValue(run('requested'))
  await show(<ProxerUpdate />)
  await click('Update now')
  expect(api.updateStatus).toHaveBeenLastCalledWith(true)
  expect(button('Update to 0.24.0')!.disabled).toBe(true)
  await act(async () => dialog()!.querySelector<HTMLInputElement>('input[type=checkbox]')!.click())
  api.updateRun.mockResolvedValue(run('requested'))
  await click('Update to 0.24.0')
  expect(api.startUpdate).toHaveBeenCalledWith('0.24.0', 'm1', true)
  expect(dialog()).toBeNull()
  expect(box.textContent).toContain('Updating 0.23.0 to 0.24.0')
})

it('takes unread notes for unknown, not for none', async () => {
  api.updateStatus.mockResolvedValue(status({ state: 'unknown', items: [], unread: ['0.24.0'], mark: 'm2' }))
  await show(<ProxerUpdate />)
  expect(box.textContent).toContain('Whether there are breaking changes is not known.')
  await click('Update now')
  expect(button('Update to 0.24.0')!.disabled).toBe(true)
})

it('needs no tick without breaking changes, and asks for a new one when the server refuses', async () => {
  api.startUpdate.mockRejectedValue(new ApiError('The release notes have changed meanwhile.', 409))
  await show(<ProxerUpdate />)
  await click('Update now')
  api.updateStatus.mockResolvedValue(status(SOME))
  await click('Update to 0.24.0')
  expect(api.startUpdate).toHaveBeenCalledWith('0.24.0', 'm0', false)
  expect(dialog()!.textContent).toContain('The release notes have changed meanwhile.')
  expect(button('Update to 0.24.0')!.disabled).toBe(true)
})

it('asks whether it started when the answer got lost, and starts nothing twice', async () => {
  api.startUpdate.mockRejectedValue(new TypeError('Failed to fetch'))
  await show(<ProxerUpdate />)
  await click('Update now')
  api.updateRun.mockResolvedValue(run('running'))
  await click('Update to 0.24.0')
  expect(api.startUpdate).toHaveBeenCalledTimes(1)
  expect(dialog()).toBeNull()
  expect(box.textContent).toContain('Updating 0.23.0 to 0.24.0')
})

it('waits while Proxer restarts and then loads the new page', async () => {
  api.updateRun.mockResolvedValue(run('running', { step: 'Building the web UI', log: 'npm ci' }))
  await show(<ProxerUpdate />)
  expect(box.querySelector('[role=status]')!.textContent).toBe('Building the web UI')
  api.updateRun.mockRejectedValue(new TypeError('Failed to fetch'))
  await act(async () => vi.advanceTimersByTimeAsync(2500))
  expect(box.querySelector('[role=status]')!.textContent).toBe('Proxer restarts')
  expect(box.querySelector('pre')!.textContent).toBe('npm ci')
  await act(async () => vi.advanceTimersByTimeAsync(6 * 60_000))
  expect(box.textContent).toContain('proxer-rollback')
  api.updateRun.mockResolvedValue(run('succeeded', { installed: '0.24.0' }))
  await act(async () => vi.advanceTimersByTimeAsync(2500))
  expect(reloadApp).toHaveBeenCalledTimes(1)
})

it('says how it ended: failed and gone back, or done', async () => {
  api.updateRun.mockResolvedValue(run('running'))
  await show(<ProxerUpdate />)
  api.updateRun.mockResolvedValue(run('failed', { error: 'The service did not start.', rollback: 'done', log: 'boom' }))
  await act(async () => vi.advanceTimersByTimeAsync(2500))
  expect(reloadApp).not.toHaveBeenCalled()
  expect(box.textContent).toContain('The update to 0.24.0 failed')
  expect(box.textContent).toContain('Proxer went back to 0.23.0 by itself.')
  api.updateRun.mockResolvedValue(run('succeeded', { installed: '0.24.0', finished: Date.now() / 1000 }))
  await show(<ProxerUpdate key="again" />)
  expect(box.textContent).toContain('Proxer was updated to 0.24.0')
  // a failure is no news once another version is there
  api.updateRun.mockResolvedValue(run('failed', { rollback: 'done', installed: '0.24.1' }))
  await show(<ProxerUpdate key="terminal" />)
  expect(box.textContent).not.toContain('failed')
  // it is news for a day only
  api.updateRun.mockResolvedValue(run('succeeded', { installed: '0.24.0', finished: Date.now() / 1000 - 2 * 86400 }))
  await show(<ProxerUpdate key="later" />)
  expect(box.textContent).not.toContain('Proxer was updated')
})

it('names the rollback point of an update that was cut off, also when the new version is there already', async () => {
  const cut = { error: 'The update was cut off.', point: 'p1' }
  api.updateRun.mockResolvedValue(run('interrupted', { ...cut, installed: '0.24.0' }))
  await show(<ProxerUpdate />)
  expect(box.textContent).toContain('The update to 0.24.0 was cut off')
  api.updateRun.mockResolvedValue(run('failed', { ...cut, rollback: 'failed' }))
  await show(<ProxerUpdate key="failed" />)
  expect(box.textContent).toContain('Run proxer-rollback p1 in the container')
  api.updateRun.mockResolvedValue(run('interrupted', { error: 'x', installed: '0.24.0' }))
  await show(<ProxerUpdate key="other" />)
  expect(box.textContent).not.toContain('was cut off')
})

it('says why it cannot start', async () => {
  api.updateStatus.mockResolvedValue(status(NONE, { start: { possible: false, blockers: [{ id: 'runs', text: '1 run is going.' }] } }))
  await show(<ProxerUpdate />)
  expect(button('Update now')!.disabled).toBe(true)
  expect(box.textContent).toContain('1 run is going.')
})

it('shows a viewer the changes, without the button and without asking for the run', async () => {
  await show(<ProxerUpdate />, false)
  expect(box.textContent).toContain('Update available: Proxer 0.24.0')
  expect(button('Update now')).toBeUndefined()
  expect(api.updateRun).not.toHaveBeenCalled()
})

it('tells admins on every page, and nobody else', async () => {
  function Shell({ admin }: { admin: boolean }) { useReleaseWatch(admin); return <span>{useNewRelease() ?? 'nothing'}</span> }
  await show(<Shell admin={false} />)
  expect(api.updateStatus).not.toHaveBeenCalled()
  expect(box.textContent).toBe('nothing')
  await show(<Shell admin />)
  expect(api.updateStatus).toHaveBeenCalledWith()
  expect(box.textContent).toBe('0.24.0')
  api.updateStatus.mockResolvedValue(status(NONE, { target: { version: '0.24.0', state: 'current', detail: '' } }))
  await act(async () => vi.advanceTimersByTimeAsync(16 * 60_000))
  expect(box.textContent).toBe('nothing')
})
