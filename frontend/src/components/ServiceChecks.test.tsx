import { readFileSync } from 'node:fs'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import type { Me, ServiceCheck, ServiceReport } from '../types'
import ServiceChecks from './ServiceChecks'

const NOW = Date.now() / 1000
const admin: Me = { kind: 'user', name: 'admin', role: 'admin', scope: 'admin', admin: true }
const check = (over: Partial<ServiceCheck>): ServiceCheck => ({
  module: 'nginx', source: '', name: 'Web page', type: 'http', target: 'http://127.0.0.1/', status: 'ok', reason: 'HTTP 200', ms: 12,
  checked: NOW, since: NOW, history: [[NOW - 60, 3, 0, 0, 12]], ...over,
})
const report = (checks: ServiceCheck[], waiting: string[] = [], error: string | null = null): ServiceReport => ({
  interval_min: 5, summary: { ok: 1, failed: 1, unknown: 0 }, machines: [{ name: 'web', checked: NOW, error, checks, waiting }],
})
let root: Root
let box: HTMLDivElement
const render = async (name = 'web') => {
  await act(async () => { root.render(<MeContext.Provider value={admin}><ServiceChecks name={name} /></MeContext.Provider>) })
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('ServiceChecks', () => {
  it('shows what answers, what does not and why', async () => {
    vi.spyOn(api, 'serviceChecks').mockResolvedValue(report([check({}), check({ name: 'Port', status: 'failed', reason: 'connection refused', ms: 1 })], ['grafana']))
    await render()
    const rows = [...box.querySelectorAll('tbody tr')].map((r) => r.textContent)
    // what does not answer comes first
    expect(rows[0]).toContain('connection refused')
    expect(rows[1]).toContain('answers')
    expect(rows[1]).toContain('12 ms')
    expect(box.textContent).toContain('grafana: the module has service checks')
    expect(box.querySelectorAll('.svc-history')[1].querySelectorAll('i.ok').length).toBe(1)
    expect(box.querySelector('button')!.textContent).toBe('Check now')
  })
  it('keeps all bars of the day in view in a narrow card', async () => {
    vi.spyOn(api, 'serviceChecks').mockResolvedValue(report([check({})]))
    await render()
    expect(box.querySelectorAll('.services-wrap > .services .svc-day > .svc-history > i').length).toBe(48)
    // no layout in the tests: the rules this rests on are there, a line of its own and bars that shrink
    const css = readFileSync('src/index.css', 'utf8')
    expect(css).toMatch(/\.services-wrap \{ container-type: inline-size; \}/)
    expect(css).toMatch(/@container \(max-width: 759px\) \{[^@]*\.svc-day \{ grid-column: 1 \/ -1; \}[^@]*\.svc-history i \{ flex: 1 1 0; width: auto;/)
  })
  it('is not there on a machine without checks', async () => {
    vi.spyOn(api, 'serviceChecks').mockResolvedValue(report([check({})]))
    await render('other')
    expect(box.textContent).toBe('')
  })
})
