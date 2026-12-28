import { fmtUptime } from './components/LiveStatus'
import type { MapLink, MapPart, MapReport, MapState } from './types'

/**
 * The page Map without its looks: what stands where, what the selected part depends on, and where the lines run.
 * What is connected with what comes from the server (backend/proxer/labmap.py); nothing here adds a connection.
 */

/** A machine with what runs on it. */
export type Box = { machine: MapPart; items: MapPart[] }
/** One sheet in the middle: a Proxmox node, the hardware, or what has no place. `idle` is folded. */
export type Sheet = { id: string; title: string; sub: string; node?: MapPart; boxes: Box[]; idle: Box[]; loose: MapPart[] }
export type Layout = { access: MapPart[]; storage: MapPart[]; other: MapPart[]; sheets: Sheet[] }

const UNKNOWN: MapState = { state: 'none', text: 'not known' }
export const stateOf = (r: MapReport, id: string) => r.states[id] ?? UNKNOWN
/** Something a person has to look at. */
export const needsLook = (s: MapState) => s.state === 'bad' || s.state === 'warn'

/** Where every part stands, in the order of the answer: a part keeps its place whatever its state. `attention`: only machines with a problem on them, and all of a node that has one. */
export function layout(r: MapReport, attention = false): Layout {
  const services = r.parts.filter((p) => p.kind === 'service')
  const serving = new Set(r.connections.filter((c) => c.kind === 'runs-on' && c.from.startsWith('service:')).map((c) => c.to))
  const on = new Map<string, MapPart[]>()
  const loose: MapPart[] = []
  for (const p of r.parts) {
    if (p.kind !== 'app' && p.kind !== 'database') continue
    if (!p.machine) loose.push(p)
    else on.set(p.machine, [...(on.get(p.machine) ?? []), p])
  }
  const problem = (p: MapPart) => needsLook(stateOf(r, p.id))
  const sheet = (id: string, title: string, sub: string, machines: MapPart[], node?: MapPart): Sheet => {
    // a node with a problem has one on all of its machines
    const some = attention && !(node && problem(node))
    const all = machines.map((machine) => ({ machine, items: on.get(machine.name) ?? [] })).filter((b) => !some || [b.machine, ...b.items].some(problem))
    const open = (b: Box) => some || b.items.length > 0 || serving.has(b.machine.id) || problem(b.machine) || stateOf(r, b.machine.id).state === 'busy'
    return { id, title, sub, node, boxes: all.filter(open), idle: all.filter((b) => !open(b)), loose: [] }
  }
  const machines = r.parts.filter((p) => p.kind === 'machine')
  const guests = machines.filter((m) => m.type !== 'host')
  const sheets = [
    ...r.parts.filter((p) => p.kind === 'node').map((n) => sheet(n.id, n.name, 'Proxmox node', guests.filter((m) => m.node === n.name), n)),
    sheet('no-node', 'No node yet', 'not on Proxmox', guests.filter((m) => !m.node)),
    sheet('hardware', 'Hardware', 'reached over SSH', machines.filter((m) => m.type === 'host')),
    { ...sheet('no-machine', 'Without a machine', 'their machine is not in Proxer', []), loose: loose.filter((p) => !attention || problem(p)) },
  ].filter((s) => s.boxes.length + s.idle.length + s.loose.length > 0)
  const role = (...roles: string[]) => services.filter((p) => roles.includes(p.role ?? 'other'))
  return { access: [...role('proxy'), ...role('dns')], storage: [...role('nas'), ...role('backup')], other: role('other'), sheets }
}

/** What was found on the way from one part: the connection that leads to each, nearest first, and all that were followed. */
export type Walk = { found: Map<string, MapLink>; links: Set<MapLink> }

/** Proxy and DNS lead people to a part. What rests on the part itself does not need them, so they end the way. */
const reach = (c: MapLink) => c.kind === 'proxy' || c.kind === 'dns'

/** What `id` needs, and what that needs in turn. A backup is not a need: nothing stops without it. */
export function needsOf(all: MapLink[], id: string): Walk {
  const found = new Map<string, MapLink>(), links = new Set<MapLink>(), todo = [id]
  for (let here = todo.shift(); here !== undefined; here = todo.shift()) {
    for (const c of all) {
      if (c.from !== here || c.kind === 'backup' || (reach(c) && here !== id)) continue
      links.add(c)
      if (c.to !== id && !found.has(c.to)) { found.set(c.to, c); todo.push(c.to) }
    }
  }
  return { found, links }
}

/** What needs `id`, all the way: needsOf() from the other end. */
export function neededBy(all: MapLink[], id: string): Walk {
  const found = new Map<string, MapLink>(), links = new Set<MapLink>(), todo = [id], followed = new Set(todo)
  for (let here = todo.shift(); here !== undefined; here = todo.shift()) {
    for (const c of all) {
      if (c.to !== here || c.kind === 'backup') continue
      links.add(c)
      if (c.from !== id && !found.has(c.from)) found.set(c.from, c)
      if (!reach(c) && !followed.has(c.from)) { followed.add(c.from); todo.push(c.from) }
    }
  }
  return { found, links }
}

/** The connections with a backup server: where a machine is backed up, or what a server holds. */
export const backupsOf = (all: MapLink[], id: string) => new Map(all.filter((c) => c.kind === 'backup' && (c.from === id || c.to === id)).map((c) => [c.from === id ? c.to : c.from, c]))

/**
 * What to look at first when a part does not answer: the deepest thing it needs that has a problem itself. A proxy or a
 * DNS server is no reason, the check asks the part directly. The node a machine is on counts, it is on no line.
 */
export function causeOf(r: MapReport, id: string): MapPart | null {
  const part = r.parts.find((p) => p.id === id), own = stateOf(r, id)
  if (!part || part.kind === 'service' || !(own.state === 'bad' || (own.state === 'none' && part.kind !== 'machine'))) return null
  const nodes: MapLink[] = r.parts.filter((p) => p.kind === 'machine' && p.node).map((p) => ({ from: p.id, to: `node:${p.node}`, kind: 'runs-on', reason: '' }))
  const all = [...r.connections.filter((c) => !reach(c)), ...nodes]
  // a machine that is off on purpose is no problem of its own, but it is the reason here
  const wrong = (x: string) => needsLook(stateOf(r, x)) || (x.startsWith('machine:') && stateOf(r, x).state === 'off')
  const found = [...needsOf(all, id).found.keys()].filter(wrong)
  const deepest = found.filter((x) => ![...needsOf(all, x).found.keys()].some(wrong))
  const first = deepest.find((x) => stateOf(r, x).state === 'bad') ?? deepest[0] ?? found[0]
  return r.parts.find((p) => p.id === first) ?? null
}

const time = (t: number, now: number) => {
  const d = new Date(t * 1000)
  return d.toDateString() === new Date(now * 1000).toDateString() ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { day: 'numeric', month: 'short' })
}
/** The state in words: "answers in 80 ms", "does not answer since 21:15", "running 9d 4h". */
export function stateText(s: MapState, now: number): string {
  if (s.ms != null && s.state === 'ok') return `${s.text} in ${Math.round(s.ms)} ms`
  if (s.since) return `${s.text} since ${time(s.since, now)}`
  return s.uptime ? `${s.text} ${fmtUptime(s.uptime)}` : s.text
}

// --- the lines ---------------------------------------------------------------------------------------------------
/** Where a part is on the map: the outer edges of its box, and the height its lines start at. */
export type Spot = { left: number; right: number; y: number }
export type Line = { link: MapLink; d: string }
const SPREAD = [0, 7, -7, 14, -14, 20, -20]
/** How far from the sheets each kind of line runs up and down, in a gap of 64. */
const LANE = { proxy: 26, dns: 14, nas: 24, backup: 38, other: 50 }

/** Along, up or down at `mid`, and along again, with round corners. */
function path(x1: number, y1: number, mid: number, x2: number, y2: number) {
  const c = Math.min(7, Math.abs(y2 - y1) / 2), n = (v: number) => Math.round(v * 10) / 10
  if (c < 1) return `M${n(x1)} ${n(y1)}H${n(x2)}`
  const s1 = Math.sign(mid - x1), s2 = Math.sign(x2 - mid), v = Math.sign(y2 - y1)
  return `M${n(x1)} ${n(y1)}H${n(mid - s1 * c)}Q${n(mid)} ${n(y1)} ${n(mid)} ${n(y1 + v * c)}V${n(y2 - v * c)}Q${n(mid)} ${n(y2)} ${n(mid + s2 * c)} ${n(y2)}H${n(x2)}`
}

/** One line per connection with both ends in sight. They run in the gaps between the columns and in the free strip at the right of a sheet, never over a box. */
export function route(r: MapReport, spots: Map<string, Spot>, middle: { left: number; right: number }): Line[] {
  const roles = new Map(r.parts.filter((p) => p.kind === 'service').map((p) => [p.id, p.role ?? 'other']))
  const used = new Map<string, number>()
  const spread = (id: string) => { const n = used.get(id) ?? 0; used.set(id, n + 1); return SPREAD[n % SPREAD.length] }
  const out: Line[] = []
  for (const link of r.connections) {
    const a = spots.get(link.from), b = spots.get(link.to)
    const service = roles.has(link.to) ? link.to : roles.has(link.from) ? link.from : null
    if (!a || !b || (!service && link.kind === 'runs-on')) continue  // an app stands inside the box of its machine
    if (!service) {
      const s = spread(link.to)
      out.push({ link, d: path(a.right, a.y - 8, Math.max(a.right, b.right) + 22 + s * .7, b.right, b.y + s) })
      continue
    }
    const at = spots.get(service)!, part = service === link.to ? a : b
    const y = at.y + spread(service), lane = LANE[roles.get(service) as keyof typeof LANE] ?? LANE.other
    if (at.right <= middle.left) {
      const mid = middle.left - lane * (middle.left - at.right) / 64
      out.push({ link, d: path(at.right, y, mid, part.left, part.y + (link.kind === 'dns' ? 6 : 0)) })
    } else {
      const mid = middle.right + lane * (at.left - middle.right) / 64
      out.push({ link, d: path(part.right, part.y + (link.kind === 'backup' ? 8 : 0), mid, at.left, y) })
    }
  }
  return out
}

/** Drawn only for the selected part, or when asked for: with them on every machine nothing else can be seen. */
export const quiet = (c: MapLink) => c.kind === 'dns' || c.kind === 'backup' || c.kind === 'runs-on'
