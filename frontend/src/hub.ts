import { useEffect, useState } from 'react'
import { api } from './api'
import type { HubCatalog, HubSource, HubState, Module, ModuleHub } from './types'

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

/** The class of one line of a unified diff. */
export const diffLineClass = (l: string) =>
  l.startsWith('+++') || l.startsWith('---') ? 'diff-file' : l.startsWith('@@') ? 'diff-hunk' : l.startsWith('+') ? 'diff-add' : l.startsWith('-') ? 'diff-del' : undefined

export const when = (t?: number | null) => (t ? new Date(t * 1000).toLocaleString() : 'never')
export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** Loads the hub catalog; `refresh` asks every source again. */
export function useHub() {
  const [hub, setHub] = useState<HubCatalog | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const load = () => api.hub().then((h) => { setHub(h); setError(null) }).catch((e) => setError((e as Error).message))
  const refresh = async () => {
    setRefreshing(true)
    try { setHub(await api.hubRefresh()); setError(null) } catch (e) { setError((e as Error).message) } finally { setRefreshing(false) }
  }
  useEffect(() => { load() }, [])
  return { hub, error, load, refresh, refreshing }
}
