import { act, useEffect, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Me, NasShareOffer } from '../types'
import NfsShares from './NfsShares'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))
const end = vi.hoisted(() => ({ wait: async () => {} }))
vi.mock('../followJob', () => ({ jobEnd: () => end.wait() }))

const share = (path: string, over: Partial<NasShareOffer> = {}): NasShareOffer => ({
  connection: 'nas', nas: 'NAS', path, source: `nas.lab:${path}`, readonly: false, managed: true, comment: '', state: 'shared', open: 'yes', ...over,
})
let root: Root
let box: HTMLElement
let shares: NasShareOffer[]
let write: (t: string) => void
const ran: unknown[][] = []
const text = () => box.textContent ?? ''
const button = (label: string) => [...box.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === label)
const click = (label: string) => act(async () => { button(label)!.click() })
const lines = () => box.querySelector('pre')!.textContent!.split('\n').filter(Boolean)
function Form({ start, machine }: { start: string; machine?: string }) {
  const [t, setT] = useState(start)
  useEffect(() => { write = setT }, [])
  return <><NfsShares text={t} machine={machine} onAdd={(l) => setT(t ? `${t}\n${l}` : l)} /><pre>{t}</pre></>
}
const show = (start = '', machine: string | undefined = 'web01', me: Partial<Me> | null = null) =>
  act(async () => { root.render(<MeContext.Provider value={me as Me | null}><Form start={start} machine={machine} /></MeContext.Provider>) })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  ran.length = 0
  end.wait = async () => {}
  shares = [share('/mnt/tank/media')]
  Object.assign(calls, {
    nasShares: async () => ({ nas: [{ id: 'nas', name: 'NAS', pools: ['tank'], error: null }], shares: [...shares] }),
    shareWithMachines: async (...a: unknown[]) => {
      ran.push(['share', ...a])
      shares = [...shares.filter((s) => s.path !== a[1]), share(a[1] as string)]
    },
    startJob: async (...a: unknown[]) => { ran.push(a); return { id: 'j1' } },
  })
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('says why a container gets no share', async () => {
  calls.nasShares = async () => ({ nas: [{ id: 'nas', name: 'NAS', pools: ['tank'], error: null }], shares: [share('/mnt/tank/media')], problem: 'an LXC container cannot mount NFS shares' })
  await show()
  expect(text()).toContain('An LXC container cannot mount NFS shares.')
  expect(button('Add /mnt/tank/media')).toBeUndefined()
})

it('writes the line of a share and never uses a mount point twice', async () => {
  await show('nas.lab:/mnt/old/media /mnt/media')
  await click('Add /mnt/tank/media')
  expect(lines()[1]).toBe('nas.lab:/mnt/tank/media /mnt/media-2')
  expect(text()).toContain('in the list')
})

it('opens a share to the machine first, and keeps what was typed meanwhile', async () => {
  shares = [share('/mnt/tank/apps', { open: 'no' })]
  let done = () => {}
  end.wait = () => new Promise<void>((r) => { done = r })
  await show()
  await click('Open to web01 and add')
  expect(ran).toEqual([['share', 'nas', '/mnt/tank/apps', ['web01']], ['nas-apply', 'nas', { delete: false }]])
  expect(lines()).toEqual([])
  await act(async () => write('# typed'))
  await act(async () => done())
  expect(lines()).toEqual(['# typed', 'nas.lab:/mnt/tank/apps /mnt/apps'])
})

it('adds nothing when the NAS refuses', async () => {
  shares = [share('/mnt/tank/apps', { open: 'no' })]
  end.wait = async () => { throw new Error('no such pool') }
  await show()
  await click('Open to web01 and add')
  expect(text()).toContain('no such pool')
  expect(lines()).toEqual([])
})

it('adds nothing when the run succeeds but the NAS still keeps the machine out', async () => {
  shares = [share('/mnt/tank/apps', { open: 'no' })]
  calls.shareWithMachines = async () => {}
  await show()
  await click('Open to web01 and add')
  expect(text()).toContain('is not open to web01')
  expect(lines()).toEqual([])
})

it('does not offer to open what Proxer does not manage, or without the right to', async () => {
  shares = [share('/mnt/tank/apps', { open: 'no', managed: false })]
  await show()
  expect(text()).toContain('take it over')
  expect(button('Open to web01 and add')).toBeUndefined()
  shares = [share('/mnt/tank/apps', { open: 'no' })]
  await act(async () => root.render(null))
  await show('', 'web01', { scope: 'read', admin: false })
  expect(button('Open to web01 and add')).toBeUndefined()
  expect(button('New share…')).toBeUndefined()
})

it('makes a new share', async () => {
  await show()
  await click('New share…')
  expect(button('Create on the NAS and add')!.disabled).toBe(true)
  const input = box.querySelector('input')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '/mnt/tank/photos/')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('Create on the NAS and add')
  expect(ran[0]).toEqual(['share', 'nas', '/mnt/tank/photos', ['web01']])
  expect(lines()).toEqual(['nas.lab:/mnt/tank/photos /mnt/photos'])
})

it('shows nothing without a NAS', async () => {
  calls.nasShares = async () => ({ nas: [], shares: [] })
  await show()
  expect(text()).toBe('')
})
