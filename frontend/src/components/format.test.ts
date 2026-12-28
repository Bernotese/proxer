import { describe, expect, it } from 'vitest'
import type { StatusReport, VM, VMStatus } from '../types'
import { fmtValue } from '../pages/Variables'
import { fmtBytes, fmtUptime, liveState } from './LiveStatus'
import { show } from './PlanTable'
import { textToList } from './ui'

describe('liveState', () => {
  const report = (r: Partial<StatusReport> = {}) => ({ configured: true, ok: true, checked: 0, vms: {}, ...r }) as StatusReport
  const st = (s: Partial<VMStatus>) => ({ found: true, status: 'running', ...s }) as VMStatus
  const vm = (started: boolean) => ({ name: 'web01', started }) as VM

  it('is calm only when the machine is as the spec wants it', () => {
    expect(liveState(st({}), vm(true), report())).toEqual({ tone: 'ok', text: 'running', hint: undefined })
    expect(liveState(st({ status: 'stopped' }), vm(false), report())).toEqual({ tone: 'off', text: 'stopped', hint: undefined })
    expect(liveState(st({ status: 'stopped' }), vm(true), report())).toMatchObject({ tone: 'warn', hint: 'should be running' })
    expect(liveState(st({}), vm(false), report())).toMatchObject({ tone: 'warn', hint: 'should be stopped' })
  })

  it('says which size a VM still runs with after a change that needs a restart', () => {
    const live = st({ cpus: 4, maxmem: 6 * 1024 ** 3 })
    const spec = (more: Partial<VM>) => ({ ...vm(true), type: 'vm', cores: 4, memory_mb: 6144, ...more }) as VM
    expect(liveState(live, spec({}), report()).hint).toBeUndefined()
    expect(liveState(live, spec({ cores: 2 }), report())).toEqual({ tone: 'ok', text: 'running', hint: 'still with 4 CPU, 6.0 GB' })
    expect(liveState(live, spec({ cores: 2, type: 'container' }), report()).hint).toBeUndefined()
  })

  it('does not call a machine "not created" when Proxmox could not be asked', () => {
    expect(liveState(undefined, vm(true), null).text).toBe('checking…')
    expect(liveState(undefined, vm(true), report({ ok: false })).text).toBe('status unavailable')
    expect(liveState(undefined, vm(true), report({ ok: false, configured: false })).text).toBe('no token')
    // no word about it in an answer from before it was in Proxer; a machine that is not there is in the answer
    expect(liveState(undefined, vm(true), report()).text).toBe('checking…')
    expect(liveState({ found: false } as VMStatus, vm(true), report()).text).toBe('not created')
  })

  it('shows a lock (a backup, a clone) before the state', () => {
    expect(liveState(st({ lock: 'backup' }), vm(true), report())).toEqual({ tone: 'busy', text: 'backup…' })
  })
})

describe('formatting', () => {
  it.each([[0, '0 B'], [1023, '1023 B'], [1024, '1.0 KB'], [10 * 1024, '10 KB'], [1.5 * 1024 ** 3, '1.5 GB'], [5000 * 1024 ** 4, '5000 TB']])(
    '%d bytes: %s', (n, want) => expect(fmtBytes(n)).toBe(want))

  it.each([[0, '–'], [59, '0m'], [3660, '1h 1m'], [90000, '1d 1h']])('%d seconds up: %s', (s, want) => expect(fmtUptime(s)).toBe(want))

  it('a plan value: false and 0 are values, only nothing is a dash', () => {
    expect([false, 0, '', null, undefined, []].map(show)).toEqual(['false', '0', '—', '—', '—', '—'])
    expect(show(['a', { b: 1 }])).toBe('a, {"b":1}')
    expect(show('x'.repeat(61))).toHaveLength(58)
  })

  it('a variable value: false and 0 are values, empty ones stay empty', () => {
    expect([false, 0, '', null, {}, []].map(fmtValue)).toEqual(['false', '0', '', '', '', ''])
    expect(fmtValue([{ port: 80 }, 'x'])).toBe('{"port":80}, x')
  })

  it('a list field takes commas and lines and drops the empty parts', () => {
    expect(textToList(' a, b\n\nc ,, ')).toEqual(['a', 'b', 'c'])
  })
})
