/** The dashboard of the services without its looks: what is shown, in which order, and what a change writes to dashboard.yaml. */
import type { DashboardConfig, DashboardReport, DashboardTile, MapState, SharedDashboard } from './types'

export const KIOSK = '#/dashboard/kiosk'

const SHARED = '#/kiosk/'
/** The address of the lasting link. Its key stands behind the `#`: a browser sends that part to no server. */
export const sharedUrl = (key: string) => `${window.location.origin}${window.location.pathname}${SHARED}${key}`
/** The key when `hash` is a lasting link; null for every other page. What cannot be a key is an empty one. */
export const sharedKey = (hash: string) => (hash.startsWith(SHARED) ? /^[\w-]+$/.exec(hash.slice(SHARED.length))?.[0] ?? '' : null)
/** What the link shows, in the form the kiosk draws. */
export const reportOf = (s: SharedDashboard): DashboardReport => ({
  checked: s.checked, title: s.title, groups: s.groups, error: null, config: null,
  tiles: s.tiles.map((t) => ({ ...t, hidden: false, own_hidden: false, own: { name: t.name, url: t.url, description: '', icon: '', color: '', group: t.group } })),
})

/** What somebody edits: every tile there is, the hidden ones too. */
export type Draft = { title: string; groups: string[]; tiles: DashboardTile[] }
export const draftOf = (r: DashboardReport): Draft => ({ title: r.title, groups: r.groups, tiles: r.tiles })

const FIELDS = ['name', 'url', 'description', 'icon', 'color', 'group'] as const

/** dashboard.yaml for a draft: per tile only what differs from what Proxer says. Entries whose app or service is not there now stay. */
export function configOf(d: Draft, before: DashboardConfig | null): DashboardConfig {
  const there = new Set(d.tiles.map((t) => t.id))
  const used = new Set(d.tiles.map((t) => t.group))
  return {
    title: d.title.trim(),
    groups: d.groups.filter((g) => used.has(g)),
    tiles: [
      ...d.tiles.map((t) => ({
        id: t.id, hidden: t.hidden,
        ...Object.fromEntries(FIELDS.filter((f) => t[f] && (t.kind === 'link' || t[f] !== t.own[f])).map((f) => [f, t[f]])),
      // hidden only because it has no page yet: not written, so that it shows up once it has one
      })).filter((e, i) => !(e.hidden && d.tiles[i].own_hidden && Object.keys(e).length === 2)),
      ...(before?.tiles ?? []).filter((t) => !there.has(t.id)),
    ],
  }
}

/** The groups that have something to show, with their tiles. `all`: also the hidden ones, for the editor. */
export function sections({ groups, tiles }: Pick<Draft, 'groups' | 'tiles'>, q = '', all = false) {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean)
  const fits = (t: DashboardTile) => {
    const text = `${t.name} ${t.description} ${t.group} ${t.url}`.toLowerCase()
    return words.every((w) => text.includes(w))
  }
  return groups.map((name) => ({ name, tiles: tiles.filter((t) => t.group === name && (all || !t.hidden) && fits(t)) })).filter((s) => s.tiles.length > 0)
}

/** Puts a tile in front of another one, in its group; without one at the end of `group`. */
export function place(d: Draft, id: string, group: string, before?: string): Draft {
  const tile = d.tiles.find((t) => t.id === id)
  if (!tile || id === before) return d
  const rest = d.tiles.filter((t) => t.id !== id)
  const at = before ? rest.findIndex((t) => t.id === before) : -1
  const moved = { ...tile, group }
  return { ...d, groups: d.groups.includes(group) ? d.groups : [...d.groups, group], tiles: at < 0 ? [...rest, moved] : [...rest.slice(0, at), moved, ...rest.slice(at)] }
}

/** One place earlier (-1) or later (1) in its group; the same draft at its end. */
export function step(d: Draft, id: string, by: -1 | 1): Draft {
  const tile = d.tiles.find((t) => t.id === id)
  if (!tile) return d
  const row = d.tiles.filter((t) => t.group === tile.group), at = row.indexOf(tile)
  if (at + by < 0 || at + by >= row.length) return d
  return place(d, id, tile.group, by < 0 ? row[at - 1].id : row[at + 2]?.id)
}

/** A group one place up or down, counted among the ones that have tiles. */
export function stepGroup(d: Draft, name: string, by: -1 | 1): Draft {
  const used = d.groups.filter((g) => d.tiles.some((t) => t.group === g)), at = used.indexOf(name)
  if (at < 0 || at + by < 0 || at + by >= used.length) return d
  used.splice(at, 1); used.splice(at + by, 0, name)
  return { ...d, groups: used }
}

/** Another name for a group; the name of another group puts them together. */
export function renameGroup(d: Draft, from: string, to: string): Draft {
  const name = to.trim()
  if (!name || name === from) return d
  return { ...d, groups: [...new Set(d.groups.map((g) => (g === from ? name : g)))], tiles: d.tiles.map((t) => (t.group === from ? { ...t, group: name } : t)) }
}

/** A tile that was changed in the dialog, or a new one. */
export function put(d: Draft, tile: DashboardTile): Draft {
  const old = d.tiles.find((t) => t.id === tile.id)
  const groups = d.groups.includes(tile.group) ? d.groups : [...d.groups, tile.group]
  return { ...d, groups, tiles: old ? d.tiles.map((t) => (t === old ? tile : t)) : [...d.tiles, tile] }
}

/** An id for a link of one's own, from its name; never one that is there. */
export function linkId(name: string, there: string[]): string {
  const base = name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30).replace(/-+$/, '') || 'link'
  for (let n = 1; ; n++) {
    const id = `link:${n > 1 ? `${base}-${n}` : base}`
    if (!there.includes(id)) return id
  }
}

/** Why an address cannot be a link; null when it can. The backend checks it again. */
export function urlProblem(url: string): string | null {
  if (!url.trim()) return null
  try {
    const u = new URL(url.trim())
    if (!/^https?:$/.test(u.protocol)) return 'The address starts with http:// or https://'
    return u.username || u.password ? 'No user name or password in the address: everybody who sees the dashboard could read it' : null
  } catch { return 'Not an address like https://photos.lab.example' }
}

/** The address as people read it. */
export const shortUrl = (url: string) => url.replace(/^https?:\/\//, '').replace(/\/$/, '')

const LOOK = new Set(['bad', 'warn'])
/** How many of the shown tiles that are watched are fine, which are not, and how many nobody asks. */
export function summary(tiles: DashboardTile[]) {
  const seen = tiles.filter((t): t is DashboardTile & { state: MapState } => !t.hidden && !!t.state && t.state.state !== 'none' && t.state.state !== 'off')
  return { ok: seen.filter((t) => t.state.state === 'ok').length, watched: seen.length, unwatched: tiles.filter((t) => !t.hidden && !t.state).length, look: seen.filter((t) => LOOK.has(t.state.state)) }
}
