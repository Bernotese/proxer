/**
 * Where things stand on the dashboard: a board of 12 columns and as many rows as it takes. Pure functions over a list of
 * places; nothing here knows how a tile looks. Whatever is put somewhere stays there, and what is in its way goes down.
 */
import type { DashboardTile, DashboardWidget, Place, WidgetKind } from './types'

export const COLUMNS = 12
/** Height of a row and the gap between two things, in pixels of a laptop. */
export const ROW = 40, GAP = 12
export const HEADING = 'group:'
export const isHeading = (id: string) => id.startsWith(HEADING)
export const headingOf = (group: string) => HEADING + group

type Size = { w: number; h: number }
export const TILE: Size = { w: 3, h: 2 }
/** How large a widget is when it is added. */
export const WIDGET: Record<WidgetKind, Size> = {
  clock: { w: 3, h: 2 }, note: { w: 3, h: 4 }, attention: { w: 6, h: 4 }, runs: { w: 6, h: 4 }, checks: { w: 6, h: 4 }, machines: { w: 6, h: 4 }, nodes: { w: 3, h: 4 },
  services: { w: 3, h: 4 }, space: { w: 3, h: 4 }, drift: { w: 3, h: 2 }, changes: { w: 3, h: 2 }, updates: { w: 3, h: 2 }, backups: { w: 3, h: 2 }, certificates: { w: 3, h: 2 }, energy: { w: 4, h: 2 },
}
/** How small a thing can be made. */
export const smallest = (id: string): Size => (isHeading(id) ? { w: 2, h: 1 } : id.startsWith('widget:') ? { w: 2, h: 1 } : { w: 1, h: 1 })

const meets = (a: Place, b: Place) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
const byPlace = (a: Place, b: Place) => a.y - b.y || a.x - b.x
const bottom = (list: Place[]) => list.reduce((n, p) => Math.max(n, p.y + p.h), 0)
export const rows = bottom
const between = (n: number, low: number, high: number) => Math.max(low, Math.min(high, n))

/** The first place from row `y` on where something of this size fits between the columns `x0` and `x1`. */
function room(list: Place[], { w, h }: Size, y = 0, x0 = 0, x1 = COLUMNS): { x: number; y: number } {
  for (let r = y; ; r++) for (let x = x0; x + w <= x1; x++) if (!list.some((p) => meets(p, { id: '', x, y: r, w, h }))) return { x, y: r }
}

/** What is not in `fixed` and in the way of something goes down, as far as it has to. What stood below it stays below it,
 *  so nothing slips over the heading of its group. */
export function push(list: Place[], fixed: ReadonlySet<string>): Place[] {
  const placed = list.filter((p) => fixed.has(p.id)), went: [from: Place, to: Place][] = []
  for (const p of list.filter((x) => !fixed.has(x.id)).sort(byPlace)) {
    let at = p
    for (const [from, to] of went) if (from.y + from.h <= p.y && from.x < p.x + p.w && p.x < from.x + from.w) at = { ...at, y: Math.max(at.y, to.y + to.h) }
    for (let hit; (hit = placed.find((o) => meets(o, at)));) at = { ...at, y: hit.y + hit.h }
    if (at.y !== p.y) went.push([p, at])
    placed.push(at)
  }
  const now = new Map(placed.map((p) => [p.id, p]))
  return list.map((p) => now.get(p.id)!)
}

/** Whether `p` stands under the heading `h`: below it, with its middle between the edges of the heading. */
const under = (h: Place, p: Place) => p.y >= h.y + h.h && p.x + p.w / 2 >= h.x && p.x + p.w / 2 < h.x + h.w
/** The heading a thing stands under: the nearest one above it. */
export function heading(list: Place[], p: Place): Place | undefined {
  return list.filter((h) => isHeading(h.id) && h.id !== p.id && under(h, p)).sort((a, b) => b.y - a.y)[0]
}
/** A heading and everything under it; of anything else just itself. */
export function together(list: Place[], id: string): string[] {
  return isHeading(id) ? [id, ...list.filter((p) => !isHeading(p.id) && heading(list, p)?.id === id).map((p) => p.id)] : [id]
}

/** Puts the top left corner of a thing at `x`, `y`. A heading takes along what stands under it. */
export function move(list: Place[], id: string, x: number, y: number): Place[] {
  const one = list.find((p) => p.id === id)
  if (!one) return list
  const ids = new Set(together(list, id)), all = list.filter((p) => ids.has(p.id))
  const dx = between(x - one.x, -Math.min(...all.map((p) => p.x)), COLUMNS - Math.max(...all.map((p) => p.x + p.w)))
  const dy = Math.max(y - one.y, -Math.min(...all.map((p) => p.y)))
  if (!dx && !dy) return list
  return push(list.map((p) => (ids.has(p.id) ? { ...p, x: p.x + dx, y: p.y + dy } : p)), ids)
}

export function resize(list: Place[], id: string, w: number, h: number): Place[] {
  const one = list.find((p) => p.id === id)
  if (!one) return list
  const least = smallest(id)
  const to = { ...one, w: between(w, least.w, COLUMNS - one.x), h: isHeading(id) ? 1 : between(h, least.h, 24) }
  return to.w === one.w && to.h === one.h ? list : push(list.map((p) => (p === one ? to : p)), new Set([id]))
}

/** Everything goes up as far as it can. */
export function closeGaps(list: Place[]): Place[] {
  const placed: Place[] = []
  for (const p of [...list].sort(byPlace)) {
    let at = p
    while (at.y > 0 && !placed.some((o) => meets(o, { ...at, y: at.y - 1 }))) at = { ...at, y: at.y - 1 }
    placed.push(at)
  }
  return placed
}

/** Adds something: under the heading of its group when there is one, else below everything. */
export function add(list: Place[], id: string, size: Size, group?: string): Place[] {
  const h = group === undefined ? undefined : list.find((p) => p.id === headingOf(group))
  if (!h) return [...list, { id, ...size, ...room(list, size, bottom(list)) }]
  const mine = list.filter((p) => together(list, h.id).includes(p.id)), end = bottom(mine), w = Math.min(size.w, h.w)
  const at = room(list, { w, h: size.h }, h.y + 1, h.x, h.x + h.w)
  const one = { id, w, h: size.h, ...(at.y < end ? at : room(mine, { w, h: size.h }, end, h.x, h.x + h.w)) }
  return push([...list, one], new Set([id, ...mine.map((p) => p.id)]))
}

type Things = { groups: string[]; tiles: Pick<DashboardTile, 'id' | 'group' | 'hidden'>[]; widgets: Pick<DashboardWidget, 'id' | 'kind'>[]; layout: Place[] }

/** Nobody arranged anything: the widgets on top, then one group after the other. Groups with few tiles stand side by side. */
function arranged({ groups, tiles, widgets }: Omit<Things, 'layout'>): Place[] {
  const out: Place[] = []
  for (const w of widgets) out.push({ id: w.id, ...WIDGET[w.kind], ...room(out, WIDGET[w.kind]) })
  let x = 0, y = bottom(out)
  for (const g of groups) {
    const mine = tiles.filter((t) => t.group === g && !t.hidden)
    if (!mine.length) continue
    const w = Math.min(mine.length * TILE.w, COLUMNS), each = w / TILE.w
    if (x + w > COLUMNS) { x = 0; y = bottom(out) }
    out.push({ id: headingOf(g), x, y, w, h: 1 })
    mine.forEach((t, i) => out.push({ id: t.id, x: x + (i % each) * TILE.w, y: y + 1 + Math.floor(i / each) * TILE.h, ...TILE }))
    x += w
  }
  return out
}

/** Where everything that is shown stands. What is saved holds; what came later finds a place, what is gone leaves its own empty. */
export function places(d: Things): Place[] {
  const shown = d.tiles.filter((t) => !t.hidden)
  if (!d.layout.length) return arranged(d)
  const there = new Set([...shown.map((t) => t.id), ...d.widgets.map((w) => w.id), ...d.groups.map(headingOf)])
  // a file written by hand can have two things in one place
  let list = push(d.layout.filter((p) => there.has(p.id)), new Set())
  const has = new Set(list.map((p) => p.id))
  for (const w of d.widgets) if (!has.has(w.id)) list = add(list, w.id, WIDGET[w.kind])
  for (const t of shown) if (!has.has(t.id)) list = add(list, t.id, TILE, t.group)
  return list
}

/** The order to read it in: a heading, then what stands under it, from the top left. */
export function reading(list: Place[]): Place[] {
  const parts = new Map<string, Place[]>()
  for (const p of [...list].sort(byPlace)) {
    const key = isHeading(p.id) ? p.id : heading(list, p)?.id ?? ''
    parts.set(key, [...(parts.get(key) ?? []), p])
  }
  return [...parts.values()].flat()
}

/** The same things on a narrower board, in the order they are read. */
export function narrow(list: Place[], columns: number): Place[] {
  if (columns >= COLUMNS) return list
  const out: Place[] = []
  let from = 0
  for (const p of reading(list)) {
    const half = columns / 2
    const size = isHeading(p.id) ? { w: columns, h: 1 } : { h: p.h, w: p.w <= 1 ? 1 : p.w <= 2 && columns > 2 ? 2 : p.w <= 4 && columns >= 6 ? half : columns }
    if (isHeading(p.id)) from = bottom(out)
    out.push({ id: p.id, ...size, ...room(out, size, from, 0, columns) })
  }
  return out
}
export const columnsFor = (width: number) => (width >= 820 ? COLUMNS : width >= 520 ? 6 : 4)

export type Face = 'line' | 'icon' | 'stack' | 'row' | 'big'
/** How a tile is drawn in the room it has: one line, only its logo, logo above name, logo beside name, or with everything. */
export function faceOf(width: number, h: number): Face {
  const high = h * (ROW + GAP) - GAP
  if (width < 130) return high < 60 || width < 100 ? 'icon' : 'stack'
  if (h === 1) return 'line'
  return h >= 3 ? (width / high < 1.5 ? 'stack' : 'big') : 'row'
}
