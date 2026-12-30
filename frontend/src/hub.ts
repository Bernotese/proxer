import { useEffect, useState, useRef } from 'react'
import { seen } from './answers'
import { api } from './api'
import type { HubCatalog, HubSource, HubState, Module, ModuleHub } from './types'
import { stampOf } from './time'

/** The three states of a module or image in the workspace (docs/hub.md, section 4), as the UI words them. */
export const HUB_STATES: Record<HubState, { label: string; tone: 'neutral' | 'drift' | 'off'; title: string }> = {
  hub: { label: 'hub', tone: 'neutral', title: 'From the hub, unchanged' },
  modified: { label: 'modified', tone: 'drift', title: 'From the hub, changed in this workspace' },
  own: { label: 'own module', tone: 'off', title: 'Written in this workspace, not from the hub' },
}

/** Where a module comes from. A backend from before the hub sends no `hub`: such a module counts as your own. */
export const hubOf = (m: Pick<Module, 'hub'>): ModuleHub => m.hub ?? { state: 'own', version: null, source: null, update: null }

/** Compares MAJOR.MINOR.PATCH versions; a whole number n counts as n.0.0. Negative when a is older than b. */
export function cmpVersion(a: string | number, b: string | number): number {
  const parts = (v: string | number) => String(v).split('.').map((x) => Number.parseInt(x, 10) || 0)
  const x = parts(a), y = parts(b)
  for (let i = 0; i < 3; i++) if ((x[i] ?? 0) !== (y[i] ?? 0)) return (x[i] ?? 0) - (y[i] ?? 0)
  return 0
}

/** Where a module or image came from, in words: a lock `source` is an index URL, `bundled` or `upload`. */
export function sourceLabel(source: string | null | undefined, sources: HubSource[] = []): string {
  if (!source) return 'this workspace'
  if (source === 'bundled') return 'the snapshot inside Proxer'
  if (source === 'upload') return 'an uploaded archive'
  const known = sources.find((s) => s.url === source)
  if (known?.name) return known.name
  try { return new URL(source).host } catch { return source }
}

/** One user of a module, from a `used_by` entry of the hub: vm:<name>, host:<name>, baseline, job:<id>, image:<id>. */
export type ModuleUse = { kind: string; name: string; href?: string; icon: string }
const USE_KINDS: Record<string, { kind: string; icon: string; href: (name: string) => string }> = {
  vm: { kind: 'Machine', icon: 'server', href: (n) => `#/vms/${encodeURIComponent(n)}` },
  host: { kind: 'Host', icon: 'host', href: (n) => `#/hosts/${encodeURIComponent(n)}` },
  job: { kind: 'Job', icon: 'jobs', href: (n) => `#/jobs/def/${encodeURIComponent(n)}` },
  image: { kind: 'Image', icon: 'image', href: () => '#/images' },
}
/** Kind and name of a `used_by` entry; an entry in a form this UI does not know is shown as it is. */
export function moduleUse(entry: string): ModuleUse {
  if (entry === 'baseline') return { kind: 'Baseline', name: 'every machine that takes it', href: '#/modules/~baseline', icon: 'shield' }
  const at = entry.indexOf(':')
  const known = at > 0 ? USE_KINDS[entry.slice(0, at)] : undefined
  const name = entry.slice(at + 1)
  return known && name ? { kind: known.kind, name, href: known.href(name), icon: known.icon } : { kind: '', name: entry, icon: 'link' }
}

/** The class of one line of a unified diff. */
export const diffLineClass = (l: string) =>
  l.startsWith('+++') || l.startsWith('---') ? 'diff-file' : l.startsWith('@@') ? 'diff-hunk' : l.startsWith('+') ? 'diff-add' : l.startsWith('-') ? 'diff-del' : undefined

export const when = (t?: number | null) => stampOf(t, 'never')
export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** Loads the hub catalog; `refresh` asks every source again. */
/** The hub sources, for naming where a module came from on a page that does not load the catalog itself. */
export function useHubSources(skip = false): HubSource[] | undefined {
  const [sources, setSources] = useState<HubSource[]>()
  useEffect(() => {
    if (skip) return
    let stale = false
    api.hub().then((h) => { if (!stale) setSources(h.sources) }).catch(() => { /* the label falls back to the host of the URL */ })
    return () => { stale = true }
  }, [skip])
  return sources
}

export function useHub() {
  const [hub, setHub] = useState(() => seen<HubCatalog>('/api/hub'))
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const asked = useRef(0)  // an answer that comes after a later question is dropped
  const ask = async (question: () => Promise<HubCatalog>) => {
    const n = ++asked.current
    try { const h = await question(); if (n === asked.current) { setHub(h); setError(null) } } catch (e) { if (n === asked.current) setError((e as Error).message) }
  }
  const load = () => ask(api.hub)
  const refresh = async () => {
    setRefreshing(true)
    await ask(api.hubRefresh)
    setRefreshing(false)
  }
  useEffect(() => { load() }, [])
  return { hub, error, load, refresh, refreshing }
}

// The search found nothing in the workspace and sends its words on: the hub page opens with them in its filter.
let asked = ''
const waiting = new Set<() => void>()
export const askHub = (query: string) => { asked = query; waiting.forEach((f) => f()) }
export const takeHubQuery = () => { const q = asked; asked = ''; return q }
/** For the hub page that is open already: the address does not change then, so the page is told. */
export const onHubQuery = (f: () => void) => { waiting.add(f); return () => { waiting.delete(f) } }
