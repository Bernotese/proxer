import { describe, expect, it } from 'vitest'
import { backupsOf, causeOf, layout, neededBy, needsOf, route, stateText, type Spot } from './labmap'
import type { MapLink, MapPart, MapReport, MapState } from './types'

const link = (from: string, to: string, kind: MapLink['kind'], reason = ''): MapLink => ({ from, to, kind, reason })
const machine = (name: string, over: Partial<MapPart> = {}): MapPart => ({ id: `machine:${name}`, kind: 'machine', name, type: 'vm', node: 'pve', ...over })
const app = (id: string, on: string | null): MapPart => ({ id: `app:${id}`, kind: 'app', name: id, machine: on, set: id, category: '', icon: '' })
const service = (id: string, role: MapPart['role']): MapPart => ({ id: `service:${id}`, kind: 'service', name: id, role, type: id, label: id, capabilities: [] })
const PARTS: MapPart[] = [
  { id: 'node:pve', kind: 'node', name: 'pve' },
  machine('db'), machine('docs'), machine('gate'), machine('idle'), machine('pi', { type: 'host', node: null }), machine('photos'),
  app('immich', 'photos'), app('paperless', 'docs'),
  { id: 'database:db:postgresql', kind: 'database', name: 'PostgreSQL', machine: 'db', engine: 'postgresql', container: '' },
  service('dns', 'dns'), service('nas', 'nas'), service('npm', 'proxy'), service('pbs', 'backup'), service('router', 'other'),
]
const LINKS = [
  link('app:immich', 'machine:photos', 'runs-on'), link('app:paperless', 'machine:docs', 'runs-on'), link('database:db:postgresql', 'machine:db', 'runs-on'), link('service:npm', 'machine:gate', 'runs-on'),
  link('app:immich', 'database:db:postgresql', 'database'), link('app:paperless', 'database:db:postgresql', 'database'),
  link('app:paperless', 'service:npm', 'proxy', 'docs.lab'), link('machine:docs', 'service:npm', 'proxy', 'other.lab'),
  link('app:paperless', 'service:dns', 'dns'), link('machine:docs', 'service:nas', 'nas'), link('machine:docs', 'service:pbs', 'backup'), link('machine:db', 'service:pbs', 'backup'),
]
const report = (states: Record<string, Partial<MapState>> = {}, parts = PARTS): MapReport => ({
  checked: 1000, proxmox: { ok: true, error: null }, parts, connections: LINKS, unread: [],
  states: Object.fromEntries(parts.map((p) => [p.id, { state: 'ok', text: 'fine', ...states[p.id] } as MapState])),
})
const names = (boxes: { machine: MapPart }[]) => boxes.map((b) => b.machine.name)

describe('where everything stands', () => {
  it('puts guests on their node, hosts on the hardware, and folds what has nothing on it', () => {
    const l = layout(report())
    expect(l.sheets.map((s) => [s.title, names(s.boxes), names(s.idle)])).toEqual([['pve', ['db', 'docs', 'gate', 'photos'], ['idle']], ['Hardware', [], ['pi']]])
    expect(l.sheets[0].boxes[1].items.map((p) => p.id)).toEqual(['app:paperless'])
    expect([l.access, l.storage, l.other].map((c) => c.map((p) => p.name))).toEqual([['npm', 'dns'], ['nas', 'pbs'], ['router']])
  })
  it('does not fold a machine with a problem or one that is being made, and keeps the order', () => {
    expect(names(layout(report({ 'machine:idle': { state: 'warn' } })).sheets[0].boxes)).toEqual(['db', 'docs', 'gate', 'idle', 'photos'])
    expect(names(layout(report({ 'machine:idle': { state: 'busy' } })).sheets[0].boxes)).toContain('idle')
  })
  it('shows only machines with a problem on them when asked for', () => {
    expect(layout(report(), true).sheets).toEqual([])
    expect(layout(report({ 'app:paperless': { state: 'bad' } }), true).sheets.map((s) => [names(s.boxes), s.idle])).toEqual([[['docs'], []]])
  })
  it('keeps a node that is offline, with all of its machines', () => {
    const l = layout(report({ 'node:pve': { state: 'bad' }, 'machine:docs': { state: 'none' } }), true)
    expect(l.sheets.map((s) => [s.title, names(s.boxes), names(s.idle)])).toEqual([['pve', ['db', 'docs', 'gate', 'photos'], ['idle']]])
  })
  it('has a place for a machine without a node and for an app without a machine', () => {
    const l = layout(report({}, [machine('new', { node: null }), app('lost', null)]))
    expect(l.sheets.map((s) => [s.title, s.boxes.length + s.idle.length, s.loose.length])).toEqual([['No node yet', 1, 0], ['Without a machine', 0, 1]])
  })
})

describe('what depends on what', () => {
  it('follows the needs of a part all the way, but not to a backup', () => {
    const { found } = needsOf(LINKS, 'app:paperless')
    expect([...found.keys()]).toEqual(['machine:docs', 'database:db:postgresql', 'service:npm', 'service:dns', 'service:nas', 'machine:db', 'machine:gate'])
    expect(found.get('machine:db')?.from).toBe('database:db:postgresql')
  })
  it('does not take the proxy of a machine for a need of what runs on it', () => {
    // immich has no address, and its machine neither
    const { found } = needsOf([...LINKS, link('machine:photos', 'service:npm', 'proxy')], 'app:immich')
    expect(found.has('service:npm')).toBe(false)
  })
  it('finds everything that needs a part, and stops where only the way in would be gone', () => {
    expect([...neededBy(LINKS, 'machine:db').found.keys()]).toEqual(['database:db:postgresql', 'app:immich', 'app:paperless'])
    expect([...neededBy(LINKS, 'service:nas').found.keys()]).toEqual(['machine:docs', 'app:paperless'])
    // the proxy host of the machine docs says nothing about an app on it that has none
    const only = LINKS.filter((l) => l.from !== 'app:paperless' || l.kind !== 'proxy')
    expect([...neededBy(only, 'machine:gate').found.keys()]).toEqual(['service:npm', 'machine:docs'])
  })
  it('ends in a circle', () => {
    const round = [link('a', 'b', 'runs-on'), link('b', 'a', 'nas')]
    expect([...needsOf(round, 'a').found.keys()]).toEqual(['b'])
    expect([...neededBy(round, 'a').found.keys()]).toEqual(['b'])
  })
  it('knows the backups from both ends', () => {
    expect([...backupsOf(LINKS, 'machine:db').keys()]).toEqual(['service:pbs'])
    expect([...backupsOf(LINKS, 'service:pbs').keys()]).toEqual(['machine:docs', 'machine:db'])
  })
})

describe('what to look at first', () => {
  const bad = { state: 'bad' } as const
  it('is the deepest thing with a problem', () => {
    expect(causeOf(report({ 'app:paperless': bad, 'database:db:postgresql': bad, 'machine:db': { state: 'warn' } }), 'app:paperless')?.id).toBe('machine:db')
    expect(causeOf(report({ 'app:paperless': bad, 'database:db:postgresql': bad }), 'app:paperless')?.id).toBe('database:db:postgresql')
  })
  it('counts a machine that is off on purpose, and an offline node', () => {
    expect(causeOf(report({ 'app:immich': bad, 'machine:photos': { state: 'off' } }), 'app:immich')?.id).toBe('machine:photos')
    expect(causeOf(report({ 'app:immich': { state: 'none' }, 'node:pve': bad }), 'app:immich')?.id).toBe('node:pve')
  })
  it('prefers what is down to what only has an alert', () => {
    expect(causeOf(report({ 'app:paperless': bad, 'service:nas': { state: 'warn' }, 'database:db:postgresql': bad }), 'app:paperless')?.id).toBe('database:db:postgresql')
  })
  it('says nothing for an app that answers, or when only the proxy is down', () => {
    expect(causeOf(report({ 'machine:db': bad }), 'app:paperless')).toBeNull()
    expect(causeOf(report({ 'app:paperless': bad, 'service:npm': bad }), 'app:paperless')).toBeNull()
  })
})

it('says how a part is', () => {
  const at = new Date(2026, 11, 28, 21, 15).getTime() / 1000
  const clock = new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  expect(stateText({ state: 'ok', text: 'answers', ms: 80.4 }, at)).toBe('answers in 80 ms')
  expect(stateText({ state: 'bad', text: 'does not answer', since: at }, at + 60)).toBe(`does not answer since ${clock}`)
  expect(stateText({ state: 'bad', text: 'does not answer', since: at - 3 * 86400 }, at)).toMatch(/since .*25/)
  expect(stateText({ state: 'ok', text: 'running', uptime: 9 * 86400 + 3600 }, at)).toBe('running 9d 1h')
  expect(stateText({ state: 'none', text: 'not known' }, at)).toBe('not known')
})

describe('the lines', () => {
  // the sheet reaches from 254 to 900, the boxes in it from 272 to 856
  const inner = (y: number): Spot => ({ left: 272, right: 856, y })
  const spots = new Map<string, Spot>([
    ['service:npm', { left: 0, right: 190, y: 60 }], ['service:dns', { left: 0, right: 190, y: 120 }], ['service:nas', { left: 964, right: 1160, y: 60 }], ['service:pbs', { left: 964, right: 1160, y: 140 }],
    ['machine:db', inner(100)], ['database:db:postgresql', inner(100)], ['machine:docs', inner(200)], ['app:paperless', inner(200)], ['machine:gate', inner(300)], ['machine:photos', inner(400)], ['app:immich', inner(400)],
  ])
  const lines = route(report(), spots, { left: 254, right: 900 })
  it('has one for each connection in sight, none from an app to the machine around it', () => {
    expect(lines.map((l) => `${l.link.from} ${l.link.to}`)).toEqual(LINKS.filter((l) => l.kind !== 'runs-on' || l.from === 'service:npm').map((l) => `${l.from} ${l.to}`))
    expect(route(report(), new Map([...spots].filter(([id]) => id !== 'service:nas')), { left: 254, right: 900 }).some((l) => l.link.kind === 'nas')).toBe(false)
  })
  it('runs up and down only where no box is', () => {
    for (const l of lines) {
      const x = [...l.d.matchAll(/Q([\d.]+) /g)].map((m) => +m[1])
      expect(l.d).not.toContain('NaN')
      for (const at of x) expect((at > 190 && at < 254) || (at > 856 && at < 964), `${l.link.from} to ${l.link.to} at ${at}`).toBe(true)
    }
    const database = lines.filter((l) => l.link.kind === 'database').flatMap((l) => [...l.d.matchAll(/Q([\d.]+) /g)].map((m) => +m[1]))
    expect(database.every((at) => at > 856 && at < 900)).toBe(true)
  })
  it('stays in a narrow gap as well', () => {
    const narrow = new Map([...spots].map(([id, s]) => [id, id === 'service:npm' ? { ...s, right: 224 } : s]))
    const d = route(report(), narrow, { left: 254, right: 900 }).find((l) => l.link.kind === 'proxy')!.d
    const at = +/Q([\d.]+) /.exec(d)![1]
    expect(at > 224 && at < 254).toBe(true)
  })
})
