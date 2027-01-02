import { beforeEach, describe, expect, it } from 'vitest'
import type { UpdateReport } from '../types'
import { NO_FILTER, hasUpdates, isFiltered, loadFilter, matches, matchesSearch, saveFilter, type MachineFacts } from './machineFilter'

const m = (over: Partial<MachineFacts> = {}): MachineFacts => ({ name: 'web-01', kind: 'vm', ips: ['10.0.0.13'], vmid: 103, tags: ['prod', 'Edge'], state: 'ok', drift: 0, updates: false, ...over })

describe('matchesSearch', () => {
  it('finds a machine by name, IP address, VM ID and tag, whatever the case', () => {
    for (const q of ['web', 'WEB-01', '10.0.0.13', '0.0.13', '103', '10', 'prod', 'edge', '#prod', '  web  ']) expect(matchesSearch(m(), q), q).toBe(true)
    for (const q of ['db', '10.0.0.14', '104', '03', '#web', 'staging']) expect(matchesSearch(m(), q), q).toBe(false)
  })

  it('needs every word, and an empty search matches all', () => {
    expect(matchesSearch(m(), 'web #prod')).toBe(true)
    expect(matchesSearch(m(), 'web #db')).toBe(false)
    expect(matchesSearch(m(), '')).toBe(true)
  })

  it('copes with a machine that has no VM ID and no address yet', () => {
    expect(matchesSearch(m({ vmid: null, ips: [] }), 'web')).toBe(true)
    expect(matchesSearch(m({ vmid: null, ips: [] }), '103')).toBe(false)
  })
})

describe('matches', () => {
  it('combines the search with the drift counter', () => {
    const f = { ...NO_FILTER, q: 'web', drift: true }
    expect(matches(m({ drift: 2 }), f)).toBe(true)
    expect(matches(m({ drift: 0 }), f)).toBe(false)
    expect(matches(m({ name: 'db-01', drift: 2 }), f)).toBe(false)
  })

  it('filters by state and by pending updates', () => {
    expect(matches(m({ state: 'off' }), { ...NO_FILTER, state: 'off' })).toBe(true)
    expect(matches(m({ state: 'ok' }), { ...NO_FILTER, state: 'off' })).toBe(false)
    expect(matches(m({ updates: true }), { ...NO_FILTER, updates: true })).toBe(true)
    expect(matches(m(), { ...NO_FILTER, updates: true })).toBe(false)
    expect(matches(m({ is: 'incomplete' }), { ...NO_FILTER, is: 'incomplete' })).toBe(true)
    expect(matches(m({ is: 'ready' }), { ...NO_FILTER, is: 'incomplete' })).toBe(false)
    expect(matches(m(), NO_FILTER)).toBe(true)
    expect(matches(m({ kind: 'host' }), { ...NO_FILTER, kind: 'host' })).toBe(true)
    expect(matches(m(), { ...NO_FILTER, kind: 'host' })).toBe(false)
  })
})

describe('hasUpdates', () => {
  const report = (summary: Partial<UpdateReport['summary']>) => ({ summary: { packages: 0, security: 0, images_outdated: 0, reboot: false, ...summary } }) as UpdateReport
  it('counts packages and outdated images, a reboot has its own filter', () => {
    expect(hasUpdates(undefined)).toBe(false)
    expect(hasUpdates(report({}))).toBe(false)
    expect(hasUpdates(report({ packages: 3 }))).toBe(true)
    expect(hasUpdates(report({ images_outdated: 1 }))).toBe(true)
    expect(hasUpdates(report({ reboot: true }))).toBe(false)
  })
})

describe('the stored filter', () => {
  beforeEach(() => window.sessionStorage.clear())

  it('comes back as it was saved', () => {
    expect(loadFilter()).toEqual(NO_FILTER)
    const f = { q: 'web', kind: 'container' as const, state: 'ok', is: 'incomplete' as const, drift: true, updates: false }
    saveFilter(f)
    expect(loadFilter()).toEqual(f)
    expect(isFiltered(loadFilter())).toBe(true)
  })

  it('is gone after a reset, and broken content counts as no filter', () => {
    saveFilter({ ...NO_FILTER, drift: true })
    saveFilter(NO_FILTER)
    expect(window.sessionStorage.length).toBe(0)
    window.sessionStorage.setItem('proxer.machines.filter', '{not json')
    expect(loadFilter()).toEqual(NO_FILTER)
    window.sessionStorage.setItem('proxer.machines.filter', '{"q": 5, "kind": "toaster", "state": 7, "drift": "yes"}')
    expect(loadFilter()).toEqual(NO_FILTER)
  })
})
