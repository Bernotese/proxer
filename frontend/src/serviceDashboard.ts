/** The dashboard of the services without its looks: what is shown, in which order, and what a change writes to dashboard.yaml. */
import { add, headingOf, heading, isHeading, places, reading, TILE, WIDGET } from './board'
import type { DashboardConfig, DashboardReport, DashboardTheme, DashboardTile, DashboardWidget, MapState, Place, SharedDashboard, WidgetKind } from './types'

export const KIOSK = '#/dashboard/kiosk'

const SHARED = '#/kiosk/'
/** The address of the lasting link. Its key stands behind the `#`: a browser sends that part to no server. */
export const sharedUrl = (key: string) => `${window.location.origin}${window.location.pathname}${SHARED}${key}`
/** The key when `hash` is a lasting link; null for every other page. What cannot be a key is an empty one. */
export const sharedKey = (hash: string) => (hash.startsWith(SHARED) ? /^[\w-]+$/.exec(hash.slice(SHARED.length))?.[0] ?? '' : null)
/** What the link shows, in the form the kiosk draws. */
export const reportOf = (s: SharedDashboard): DashboardReport => ({
  ...s, logos: true, error: null, config: null, widgets: s.widgets.map((w) => ({ ...w, signed_in_only: false })),
  tiles: s.tiles.map((t) => ({ ...t, hidden: false, own_hidden: false, signed_in_only: false, own: { name: t.name, url: t.url, description: '', icon: '', color: '', group: t.group } })),
})

/** What somebody edits: every tile there is, the hidden ones too. An empty `layout`: arranged by itself. */
export type Draft = { title: string; theme: DashboardTheme; accent: string; logos: boolean; groups: string[]; tiles: DashboardTile[]; widgets: DashboardWidget[]; layout: Place[] }
export const draftOf = (r: DashboardReport): Draft => ({ title: r.title, theme: r.theme, accent: r.accent, logos: r.logos, groups: r.groups, tiles: r.tiles, widgets: r.widgets, layout: r.layout })

const FIELDS = ['name', 'url', 'description', 'icon', 'color', 'group'] as const

/** dashboard.yaml for a draft: per tile only what differs from what Proxer says. Entries whose app or service is not there now stay. */
export function configOf(d: Draft, before: DashboardConfig | null): DashboardConfig {
  const there = new Set(d.tiles.map((t) => t.id))
  const used = new Set([...d.tiles.map((t) => t.group), ...d.layout.filter((p) => isHeading(p.id)).map((p) => p.id.slice(headingOf('').length))])
  return {
    title: d.title.trim(), theme: d.theme, accent: d.accent, logos: d.logos,
    groups: d.groups.filter((g) => used.has(g)),
    widgets: d.widgets,
    // the place of an app that is away for now is kept as well
    layout: d.layout.length ? [...d.layout, ...(before?.layout ?? []).filter((p) => !isHeading(p.id) && !p.id.startsWith('widget:') && !there.has(p.id))] : [],
    tiles: [
      ...d.tiles.map((t) => ({
        id: t.id, hidden: t.hidden, signed_in_only: t.signed_in_only,
        ...Object.fromEntries(FIELDS.filter((f) => t[f] && (t.kind === 'link' || t[f] !== t.own[f])).map((f) => [f, t[f]])),
      // hidden only because it has no page yet: not written, so that it shows up once it has one
      })).filter((e, i) => !(e.hidden && d.tiles[i].own_hidden && !e.signed_in_only && Object.keys(e).length === 3)),
      ...(before?.tiles ?? []).filter((t) => !there.has(t.id)),
    ],
  }
}

/** The tiles that are shown and have all words of `q`, in the order they stand on the board. */
export function find(d: Draft, q: string): DashboardTile[] {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean), by = new Map(d.tiles.map((t) => [t.id, t]))
  return reading(places(d)).flatMap((p) => by.get(p.id) ?? []).filter((t) => {
    const text = `${t.name} ${t.description} ${t.group} ${t.url}`.toLowerCase()
    return words.every((w) => text.includes(w))
  })
}

/** Other places. A tile belongs to the group whose heading it stands under. */
export function laid(d: Draft, layout: Place[]): Draft {
  const at = new Map(layout.map((p) => [p.id, p]))
  return { ...d, layout, tiles: d.tiles.map((t) => {
    const p = at.get(t.id), h = p && heading(layout, p), group = h ? h.id.slice(headingOf('').length) : t.group
    return group === t.group ? t : { ...t, group }
  }) }
}
/** Another name for a group; the name of another group puts them together. */
export function renameGroup(d: Draft, from: string, to: string): Draft {
  const name = to.trim()
  if (!name || name === from) return d
  const there = d.layout.some((p) => p.id === headingOf(name))
  return {
    ...d, groups: [...new Set(d.groups.map((g) => (g === from ? name : g)))], tiles: d.tiles.map((t) => (t.group === from ? { ...t, group: name } : t)),
    layout: d.layout.flatMap((p) => (p.id !== headingOf(from) ? [p] : there ? [] : [{ ...p, id: headingOf(name) }])),
  }
}

/** A tile that was changed in the dialog, a new one, or one that is shown or hidden. */
export function put(d: Draft, tile: DashboardTile): Draft {
  const old = d.tiles.find((t) => t.id === tile.id)
  const groups = d.groups.includes(tile.group) ? d.groups : [...d.groups, tile.group]
  const stays = !tile.hidden && old && !old.hidden && old.group === tile.group
  const rest = stays ? d.layout : d.layout.filter((p) => p.id !== tile.id)
  return {
    ...d, groups, tiles: old ? d.tiles.map((t) => (t === old ? tile : t)) : [...d.tiles, tile],
    layout: stays || tile.hidden || !d.layout.length ? rest : add(rest, tile.id, TILE, tile.group),
  }
}

/** A new widget: below everything, or on top as long as nothing has a place of its own. Returns the draft and its id. */
export function addWidget(d: Draft, kind: WidgetKind): [Draft, string] {
  const id = freeId('widget:', kind, d.widgets.map((w) => w.id))
  return [{ ...d, widgets: [...d.widgets, { id, kind, title: '', text: '', signed_in_only: false }], layout: d.layout.length ? add(d.layout, id, WIDGET[kind]) : [] }, id]
}
/** A new heading, below everything. */
export function addHeading(d: Draft): [Draft, string] {
  let name = 'New group'
  for (let n = 2; d.groups.includes(name); n++) name = `New group ${n}`
  return [{ ...d, groups: [...d.groups, name], layout: add(places(d), headingOf(name), { w: 12, h: 1 }) }, headingOf(name)]
}
/** Takes something off the board: a tile is hidden, a link, a widget or a heading is gone. */
export function takeOff(d: Draft, id: string): Draft {
  const t = d.tiles.find((x) => x.id === id), layout = (isHeading(id) ? places(d) : d.layout).filter((p) => p.id !== id)
  return { ...d, layout, widgets: d.widgets.filter((w) => w.id !== id), tiles: t?.kind === 'link' ? d.tiles.filter((x) => x !== t) : t ? d.tiles.map((x) => (x === t ? { ...t, hidden: true } : x)) : d.tiles }
}

function freeId(prefix: string, base: string, there: string[]): string {
  for (let n = 1; ; n++) {
    const id = `${prefix}${n > 1 ? `${base}-${n}` : base}`
    if (!there.includes(id)) return id
  }
}
/** An id for a link of one's own, from its name; never one that is there. */
export function linkId(name: string, there: string[]): string {
  const base = name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30).replace(/-+$/, '') || 'link'
  return freeId('link:', base, there)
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

/** The themes: what they are called, and the ground they stand on when it is always the same (else the mode of the page). */
export const THEMES: { id: DashboardTheme; name: string; ground?: 'light' | 'dark'; accent?: false }[] = [
  { id: 'proxer', name: 'Proxer' }, { id: 'aurora', name: 'Aurora' }, { id: 'blocks', name: 'Blocks' }, { id: 'rack', name: 'Rack', ground: 'dark' },
  { id: 'blueprint', name: 'Blueprint', ground: 'dark' }, { id: 'terminal', name: 'Terminal', ground: 'dark' }, { id: 'eink', name: 'E-ink', ground: 'light', accent: false },
]

/** The widgets to pick from: what they are called, and what they show. */
export const WIDGETS: Record<WidgetKind, { name: string; icon: string; hue: string; text: string }> = {
  attention: { name: 'Needs attention', icon: 'alert', hue: 'amber', text: 'Everything Proxer would like you to look at' },
  runs: { name: 'Runs', icon: 'activity', hue: 'blue', text: 'Failed runs of the last day, and the latest ones' },
  drift: { name: 'Drift', icon: 'eye', hue: 'purple', text: 'Differences between the workspace and reality' },
  changes: { name: 'Open changes', icon: 'commit', hue: 'blue', text: 'What is saved but not rolled out' },
  updates: { name: 'Updates', icon: 'updates', hue: 'teal', text: 'Pending updates of the machines' },
  backups: { name: 'Backups', icon: 'disc', hue: 'coral', text: 'The last backup and restore test' },
  certificates: { name: 'Certificates', icon: 'shield', hue: 'green', text: 'Days until the next one expires' },
  services: { name: 'Service checks', icon: 'service', hue: 'green', text: 'How many answer, with the last 24 hours' },
  machines: { name: 'Machines', icon: 'machines', hue: 'teal', text: 'How many run, and how they are' },
  nodes: { name: 'Proxmox load', icon: 'server', hue: 'coral', text: 'CPU, memory and storage in use' },
  space: { name: 'Disk space', icon: 'database', hue: 'coral', text: 'The fullest disks' },
  checks: { name: 'Checks', icon: 'check', hue: 'purple', text: 'The result of every check that repeats' },
  energy: { name: 'Energy', icon: 'bolt', hue: 'amber', text: 'Watts now, and the cost of this month' },
  clock: { name: 'Clock', icon: 'clock', hue: 'gray', text: 'Time and date' },
  note: { name: 'Note', icon: 'file', hue: 'amber', text: 'A text of your own' },
}

const LOOK = new Set(['bad', 'warn'])
/** How many of the shown tiles that are watched are fine, which are not, and how many nobody asks. */
export function summary(tiles: DashboardTile[]) {
  const seen = tiles.filter((t): t is DashboardTile & { state: MapState } => !t.hidden && !!t.state && t.state.state !== 'none' && t.state.state !== 'off')
  return { ok: seen.filter((t) => t.state.state === 'ok').length, watched: seen.length, unwatched: tiles.filter((t) => !t.hidden && !t.state).length, look: seen.filter((t) => LOOK.has(t.state.state)) }
}
