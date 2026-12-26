import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { JobDef, NotifyChannel } from '../types'
import { NotificationsCard } from './NotificationsCard'
import { freeName } from './WebhookPicker'

const calls = vi.hoisted(() => ({ webhooks: [] as unknown[][], secrets: [] as unknown[] }))
vi.mock('../api', () => ({ api: {
  notificationStatus: () => Promise.resolve({ '(Discord of nightly)': { at: 1, ok: false, error: 'HTTP 404' }, gone: { at: 1, ok: false, error: 'HTTP 500' } }),
  notificationEvents: () => Promise.resolve([
    { id: 'run_failed', label: 'Any run failed', hint: '', default: true },
    { id: 'run_succeeded', label: 'Run succeeded', hint: '', default: false }]),
  saveWebhook: (...a: unknown[]) => { calls.webhooks.push(a); return Promise.resolve({ ok: true }) },
  createSecret: (b: unknown) => { calls.secrets.push(b); return Promise.resolve({}) },
} }))

let root: Root, host: HTMLElement
let now: NotifyChannel[] = []
function Page() {
  const [channels, setChannels] = useState<NotifyChannel[]>([])
  now = channels
  return <NotificationsCard channels={channels} hooks={['discord/discord']} admin onChange={setChannels} onHook={() => {}} />
}
const button = (text: string) => Array.from(document.querySelectorAll('button')).find((b) => b.textContent === text)!
const type = (sel: string, value: string) => act(async () => {
  const el = document.querySelector<HTMLInputElement>(sel)!
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  calls.webhooks = []; calls.secrets = []
  host = document.createElement('div'); document.body.append(host)
  root = createRoot(host)
  await act(async () => root.render(<Page />))
})
afterEach(async () => { await act(async () => root.unmount()); host.remove() })

describe('NotificationsCard', () => {
  it('takes a pasted Discord URL, stores it as a secret and keeps only its name', async () => {
    await act(async () => button('+ Discord').click())
    await type('input[type=password]', ' https://discord.com/api/webhooks/1/x ')
    await act(async () => button('Store and use').click())
    expect(calls.webhooks).toEqual([['discord/discord-2', 'https://discord.com/api/webhooks/1/x']])
    expect(now).toEqual([{ type: 'discord', name: 'discord', events: ['run_failed'], secret: 'discord/discord-2', mention: null }])
  })

  it('stores the address of a generic webhook as a URL entry', async () => {
    await act(async () => button('+ Webhook').click())
    await type('input[type=password]', 'http://10.0.0.9/hook')
    await act(async () => button('Store and use').click())
    expect(calls.secrets).toMatchObject([{ name: 'webhook/webhook', kind: 'url', value: 'http://10.0.0.9/hook' }])
    expect(now[0]).toMatchObject({ type: 'webhook', secret: 'webhook/webhook', token_header: 'Authorization' })
  })

  it('finds a name that is valid and free', () => {
    expect(freeName('discord', 'My Ops!', [])).toBe('discord/my-ops')
    expect(freeName('discord', '…', ['discord/webhook'])).toBe('discord/webhook-2')
  })
})

it('says which jobs a channel without events is for, and when there is none', async () => {
  const ch = (name: string, events: string[]): NotifyChannel => ({ type: 'discord', name, events, secret: 'discord/ops', mention: null })
  const job = { id: 'nightly', name: 'Nightly', notify: { channels: [{ channel: 'jobs', on: ['failure'] }, { channel: 'both', on: ['failure'] }] } } as unknown as JobDef
  await act(async () => root.render(<NotificationsCard channels={[ch('jobs', []), ch('both', ['run_failed']), ch('left', [])]} jobs={[job]} hooks={[]} admin onChange={() => {}} onHook={() => {}} />))
  const rows = [...document.querySelectorAll('.channel-row')].map((r) => r.textContent)
  expect(rows[0]).toContain('nothing but the job Nightly')
  expect(rows[1]).toContain('1 event + the job Nightly')
  expect(rows[2]).toContain('no events')
  expect(rows[2]).toContain('nothing is sent there')
})

it('shows a failed message to a webhook that is no channel yet', () => {
  expect(document.body.textContent).toContain('old webhook (Discord of nightly) failed: HTTP 404')
  expect(document.body.textContent).not.toContain('HTTP 500')
})
