import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { OwnConfig } from '../types'
import Service from './Service'

const entry = (name: string, value: string, more = {}) => ({ name, default: value, value, saved: value, source: 'default' as const, pending: false, live: false, ...more })
const CONFIG: OwnConfig = {
  file: '/etc/proxer/proxer.env', writable: true, problem: null, pending: [], others: ['MY_TOKEN'],
  entries: [entry('PROXER_FORWARDED_ALLOW_IPS', '127.0.0.1'), entry('PROXER_LOG_FORMAT', 'text'), entry('PROXER_GIT_NAME', 'Proxer'), entry('PROXER_GIT_EMAIL', 'proxer@localhost')],
  facts: [{ group: 'service', label: 'Login', name: 'PROXER_AUTH', value: 'on', how: 'Only in a terminal.', source: 'default' }],
  certificate: {
    file: '/etc/proxer/tls/proxer.crt', key_file: '/etc/proxer/tls/proxer.key', pending: false, problem: null,
    info: { names: ['proxer.lab'], subject: 'CN=proxer', issuer: 'CN=proxer', self_signed: true, not_before: 0, not_after: Date.now() / 1000 + 86_400 * 90.5, sha256: 'AA:BB' },
  },
  restart: { problem: null, runs: 0 },
}
const s = vi.hoisted(() => ({ config: null as unknown, sent: [] as unknown[], restart: null as null | (() => Promise<unknown>), back: true, wait: Promise.resolve() as Promise<void> }))
vi.mock('../api', () => ({ api: {
  ownConfig: () => Promise.resolve(structuredClone(s.config)),
  saveOwnConfig: (v: unknown) => { s.sent.push(v); return s.wait.then(() => structuredClone(s.config)) },
  checkWebCertificate: (c: string, k: string) => { s.sent.push(['check', c, k]); return k === 'slow' ? s.wait.then(() => ({ info: CONFIG.certificate!.info!, warnings: [] })) : k === 'bad' ? Promise.reject(new Error('the key does not belong to this certificate')) : Promise.resolve({ info: { ...CONFIG.certificate!.info!, names: ['new.lab'] }, warnings: ['It is self-signed.'] }) },
  saveWebCertificate: (c: string, k: string) => { s.sent.push(['save', c, k]); return Promise.resolve({ ...structuredClone(CONFIG), pending: ['certificate'] }) },
  restartProxer: () => s.restart!(),
} }))
vi.mock('../reconnect', () => ({ instance: () => Promise.resolve('a'), waitForRestart: (_: string, o: { onAway: () => void }) => { o.onAway(); return Promise.resolve(s.back) } }))

let root: Root, host: HTMLElement
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('confirm', () => true)
  s.config = structuredClone(CONFIG); s.sent = []; s.back = true; s.wait = Promise.resolve(); s.restart = () => Promise.resolve({ restarting: true })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove() })
const show = () => act(async () => root.render(<Service />))
const button = (text: string) => Array.from(document.querySelectorAll('button')).find((b) => b.textContent === text)!
const type = (el: HTMLInputElement | HTMLTextAreaElement, v: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, v)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})
const input = (value: string) => Array.from(document.querySelectorAll('input')).find((i) => i.value === value)!

describe('Proxer service', () => {
  it('sends only what was changed, and a default as nothing', async () => {
    s.config = { ...CONFIG, entries: CONFIG.entries.map((e) => (e.name === 'PROXER_GIT_NAME' ? { ...e, saved: 'Lab', value: 'Lab', source: 'file' } : e)) }
    await show()
    expect(button('Save').disabled).toBe(true)
    await type(input('127.0.0.1'), '10.0.0.5 ')
    await type(input('Lab'), 'Proxer')
    expect(button('Restart Proxer').disabled).toBe(true)  // save first
    await act(async () => button('Save').click())
    expect(s.sent).toEqual([{ PROXER_FORWARDED_ALLOW_IPS: '10.0.0.5', PROXER_GIT_NAME: null }])
  })

  it('writes a default that has to win over a value from outside of the file', async () => {
    s.config = { ...CONFIG, entries: CONFIG.entries.map((e) => (e.name === 'PROXER_GIT_NAME' ? { ...e, saved: 'Lab', value: 'Lab', source: 'environment' } : e)) }
    await show()
    await type(input('Lab'), 'Proxer')
    await act(async () => button('Save').click())
    expect(s.sent).toEqual([{ PROXER_GIT_NAME: 'Proxer' }])
  })

  it('keeps what is typed while it saves', async () => {
    let done = () => {}
    s.wait = new Promise((r) => { done = r })
    await show()
    await type(input('Proxer'), 'Lab')
    await act(async () => button('Save').click())
    await type(input('proxer@localhost'), 'lab@localhost')
    s.config = { ...CONFIG, entries: CONFIG.entries.map((e) => (e.name === 'PROXER_GIT_NAME' ? { ...e, saved: 'Lab' } : e)) }
    await act(async () => done())
    expect(input('lab@localhost')).toBeTruthy()
    expect(button('Save').disabled).toBe(false)
  })

  it('allows the restart when the runs are done, without losing an edit', async () => {
    vi.useFakeTimers()
    try {
      s.config = { ...CONFIG, restart: { problem: null, runs: 1 } }
      await show()
      await type(input('Proxer'), 'Lab')
      s.config = CONFIG
      await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
      expect(host.textContent).not.toContain('going or waiting')
      expect(input('Lab')).toBeTruthy()
    } finally { vi.useRealTimers() }
  })

  it('drops the answer about a certificate that was changed meanwhile', async () => {
    let done = () => {}
    s.wait = new Promise((r) => { done = r })
    await show()
    await act(async () => button('Replace…').click())
    const [cert, key] = Array.from(document.querySelectorAll('textarea'))
    await type(cert, 'crt'); await type(key, 'slow')
    await act(async () => button('Check').click())
    await type(key, 'other')
    await act(async () => done())
    expect(button('Replace the certificate')).toBeUndefined()
    expect(button('Check').disabled).toBe(false)
  })

  it('says what waits, restarts and says when Proxer is back', async () => {
    s.config = { ...CONFIG, pending: ['PROXER_LOG_FORMAT'] }
    await show()
    expect(host.textContent).toContain('only in use after a restart: Log format')
    s.config = CONFIG
    await act(async () => button('Restart Proxer').click())
    expect(host.textContent).toContain('Proxer is back.')
    expect(host.textContent).not.toContain('only in use after')
  })

  it('says why it cannot restart, and what to do when Proxer does not come back', async () => {
    s.config = { ...CONFIG, restart: { problem: null, runs: 2 } }
    await show()
    expect(button('Restart Proxer').disabled).toBe(true)
    expect(host.textContent).toContain('2 runs are going or waiting')
    await act(async () => root.unmount()); root = createRoot(host)
    s.config = CONFIG; s.restart = () => Promise.reject(new Error('Proxer is being updated'))
    await show()
    await act(async () => button('Restart Proxer').click())
    expect(host.textContent).toContain('Proxer is being updated')
    s.restart = () => Promise.resolve({}); s.back = false
    await act(async () => button('Restart Proxer').click())
    expect(host.textContent).toContain('has not answered for two minutes')
  })

  it('replaces the certificate only after a look at it', async () => {
    await show()
    await act(async () => button('Replace…').click())
    const [cert, key] = Array.from(document.querySelectorAll('textarea'))
    await type(cert, 'crt'); await type(key, 'bad')
    await act(async () => button('Check').click())
    expect(document.body.textContent).toContain('does not belong')
    await type(key, 'good')
    await act(async () => button('Check').click())
    expect(document.body.textContent).toContain('new.lab')
    expect(s.sent.some((x) => (x as string[])[0] === 'save')).toBe(false)
    await act(async () => button('Replace the certificate').click())
    expect(s.sent.at(-1)).toEqual(['save', 'crt', 'good'])
    expect(document.querySelector('textarea')).toBeNull()
  })

  it('shows no value of what was added by hand', async () => {
    await show()
    expect(host.textContent).toContain('MY_TOKEN')
    expect(host.textContent).toContain('Their values are not shown')
  })
})
