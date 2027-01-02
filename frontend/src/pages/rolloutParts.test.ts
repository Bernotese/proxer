import { describe, expect, it } from 'vitest'
import type { AppOut, Change, OpenChanges, States } from '../types'
import { checksFor, firstPick, partsOf, runsFor } from './rolloutParts'

const open: OpenChanges = {
  count: 6,
  machines: [
    { name: 'web01', kind: 'changed', type: 'vm', changes: [
      { area: 'proxmox', field: 'cores', from: 2, to: 4 }, { area: 'guest', module: 'nginx', what: 'inputs', part: 'own' },
      { area: 'guest', module: 'users', what: 'inputs', part: 'baseline' }] },
    { name: 'web02', kind: 'changed', type: 'vm', changes: [{ area: 'guest', module: 'users', what: 'inputs', part: 'baseline' }] },
    { name: 'db01', kind: 'changed', type: 'vm', changes: [{ area: 'proxmox', field: 'image', from: 'a', to: 'b' }] },
    { name: 'new01', kind: 'new', type: 'vm', changes: [] },
    { name: 'old01', kind: 'removed', type: 'vm', changes: [] },
    { name: 'app01', kind: 'changed', type: 'vm', changes: [{ area: 'guest', module: 'immich', what: 'inputs', part: 'app:immich' }] },
  ],
  baseline: { machines: ['web01', 'web02', 'app01'], outdated: ['web01', 'web02'] },
}
const m = (name: string, state: string, reason = '') => ({ name, state, reason, kind: 'vm', next: null, busy: null, run: null })
const states = {
  proxmox: true,
  machines: [m('web01', 'changes'), m('stuck01', 'incomplete', 'Docker was not restarted')],
  apps: [{ id: 'immich', machine: 'app01', state: 'changes', reason: '' }, { id: 'wiki', machine: 'new01', state: 'new', reason: '' }, { id: 'fine', machine: 'app01', state: 'ready', reason: '' }],
} as unknown as States
const app = (id: string) => ({ app: { id }, name: id, problem: '' }) as unknown as AppOut
const parts = partsOf(open, states, [app('immich'), app('wiki'), app('fine')], [{ vm: 'db01', kind: 'replace' } as Change])

describe('the parts of a rollout', () => {
  it('sorts what is open by where it comes from', () => {
    expect(parts.baseline).toEqual({ machines: ['web01', 'web02', 'app01'], outdated: ['web01', 'web02'], what: ['users settings'] })
    expect(parts.apps.map((a) => [a.id, a.needs])).toEqual([['immich', null], ['wiki', 'new01']])
    // web02 has only changes of the baseline, app01 only those of an app
    expect(parts.machines.map((x) => [x.name, x.kind])).toEqual([['web01', 'changed'], ['db01', 'changed'], ['new01', 'new'], ['old01', 'removed'], ['stuck01', 'incomplete']])
    expect(parts.machines[0].text).toBe('CPU cores 2 → 4, nginx settings')
    expect(parts.machines[4].text).toBe('Docker was not restarted')
  })

  it('never picks a machine that would be rebuilt or destroyed', () => {
    const p = firstPick(parts)
    expect([...p.machines]).toEqual(['web01', 'new01', 'stuck01'])
    expect(parts.machines.find((x) => x.name === 'db01')!.why).toContain('built again')
    // not even when it is asked for
    p.machines.add('db01').add('old01')
    expect(JSON.stringify(runsFor(parts, p))).not.toMatch(/db01|old01/)
  })

  it('starts one run per kind of change, new machines first and apps last', () => {
    expect(runsFor(parts, firstPick(parts))).toEqual([
      { action: 'deploy', target: null, options: { machines: ['new01', 'stuck01'] } },
      { action: 'configure', target: null, options: { part: 'baseline', machines: ['web01', 'web02'] } },
      { action: 'deploy', target: null, options: { part: 'own', machines: ['web01'] } },
      { action: 'app-install', target: 'immich', options: {} },
      { action: 'app-install', target: 'wiki', options: {} },
    ])
  })

  it('rolls the baseline out alone', () => {
    const only = { baseline: new Set(['app01']), machines: new Set<string>(), apps: new Set<string>() }
    expect(runsFor(parts, only)).toEqual([{ action: 'configure', target: null, options: { part: 'baseline', machines: ['app01'] } }])
    expect(checksFor(parts, only)).toEqual([{ action: 'check', target: null, options: { part: 'baseline', machines: ['app01'] } }])
  })

  it('compares only what is there', () => {
    const runs = checksFor(parts, firstPick(parts))
    expect(runs.every((r) => r.action === 'check')).toBe(true)
    expect(JSON.stringify(runs)).not.toMatch(/new01|wiki/)
  })
})
