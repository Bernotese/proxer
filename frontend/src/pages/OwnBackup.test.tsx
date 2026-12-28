import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Me, OwnBackup } from '../types'
import OwnBackupCard from './OwnBackup'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))
vi.mock('../followJob', () => ({ jobEnd: async () => {} }))

const NOW = Date.now() / 1000
const data = (over: Partial<OwnBackup> = {}): OwnBackup => ({
  local: { folder: '/b', count: 2, newest: { file: 'proxer-1.tar.gz.enc', time: NOW - 7200, size: 2 ** 20, encrypted: true } },
  encrypted: true, target: { nfs: '', keep: 30 }, last: null, ...over,
})
const onNas = { target: { nfs: 'nas.lab:/mnt/tank/proxer', keep: 30 } }
const last = { target: 'nas.lab:/mnt/tank/proxer', checked: NOW - 3600, ok: true, error: null, file: 'x', size: 1, copies: 3 }
let root: Root
let box: HTMLElement
const ran: unknown[][] = []
const text = () => box.textContent ?? ''
const button = (label: string) => [...box.querySelectorAll('button')].find((b) => b.textContent === label)
const click = (label: string) => act(async () => { button(label)!.click() })
const show = (admin = true) => act(async () => { root.render(<MeContext.Provider value={{ scope: 'write', admin } as Me}><OwnBackupCard /></MeContext.Provider>) })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('confirm', vi.fn(() => true))
  for (const k of Object.keys(calls)) delete calls[k]
  ran.length = 0
  Object.assign(calls, {
    ownBackup: async () => data(),
    nasShares: async () => ({ nas: [{ id: 'nas', name: 'NAS', pools: ['tank'], error: null }], shares: [] }),
    setOwnBackupTarget: async (b: unknown) => { ran.push(['target', b]); return { ...data(onNas), apply: 'nas' } },
    startJob: async (...a: unknown[]) => { ran.push(a); return { id: 'j1' } },
    runOwnBackup: async () => { ran.push(['run']); return data({ ...onNas, last }) },
  })
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('sets the NAS up, applies it and makes the first copy', async () => {
  await show()
  expect(text()).toContain('no copy. If the disk')
  await click('Copy to the NAS…')
  await click('Save and copy now')
  expect(ran).toEqual([['target', { nas: 'nas', dataset: 'tank/proxer', keep: 30 }], ['nas-apply', 'nas', { delete: false }], ['run']])
  expect(text()).toContain('3 copies')
})

it('Change starts from what is set', async () => {
  calls.ownBackup = async () => data({ target: { nfs: 'nas.lab:/mnt/fast/keep', keep: 5 }, managed: { nas: 'second', dataset: 'fast/keep' }, last })
  await show()
  await click('Change…')
  await click('Save and copy now')
  expect(ran[0]).toEqual(['target', { nas: 'second', dataset: 'fast/keep', keep: 5 }])
  calls.ownBackup = async () => data({ ...onNas, last: { ...last, error: 'old ones were not removed' } })
  await act(async () => root.render(null))
  await show()
  expect(text()).toContain('old ones were not removed')
  await click('Change…')
  await click('Save and copy now')
  expect(ran[3]).toEqual(['target', { nfs: 'nas.lab:/mnt/tank/proxer', keep: 30 }])
})

it('offers no copy while backups are not encrypted, and says why', async () => {
  calls.ownBackup = async () => data({ encrypted: false })
  await show()
  expect(text()).toContain('Not encrypted')
  expect(button('Copy to the NAS…')!.disabled).toBe(true)
  expect(button('Copy to the NAS…')!.title).toContain('set a passphrase first')
  expect(document.querySelector('a[href="#/settings/git"]')).not.toBeNull()
})

it('says why the last copy failed, and stops copying', async () => {
  calls.ownBackup = async () => data({ ...onNas, last: { ...last, ok: false, error: 'the share is full', copies: null } })
  calls.settings = async () => ({ log_level: null, own_backup: onNas.target })
  calls.saveSettings = async (s: unknown) => { ran.push(['save', s]) }
  await show()
  expect(text()).toContain('the share is full')
  await click('Stop')
  expect(ran).toEqual([['save', { log_level: null, own_backup: { nfs: '', keep: 30 } }]])
})

it('only an admin sets where the copies go', async () => {
  await show(false)
  expect(button('Copy to the NAS…')).toBeUndefined()
  expect(button('Back up now')).toBeTruthy()
})
