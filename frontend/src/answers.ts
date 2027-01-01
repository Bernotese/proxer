/**
 * The last answers of the lists the pages show. A page opened again starts with what it showed last (seen) and asks
 * at the same time. An answer that did not change is the same object as before, so a page that polls has nothing to
 * draw. Nothing is kept over a write: what is on the screen after a save is always asked after it.
 */
const KEPT = new Set(['status', 'vms', 'hosts', 'nodes', 'jobs', 'job-defs', 'updates', 'vulns', 'drift', 'certificates',
  'service-checks?history=true', 'space', 'sizing', 'map', 'dashboard', 'energy', 'energy/history?period=hour', 'energy/history?period=day', 'energy/history?period=month', 'what-runs', 'documentation?text=true', 'needs', 'checks', 'schedules', 'backups', 'restore-tests', 'apps', 'app-sets', 'modules', 'images', 'hub',
  'ai', 'ai?check=false', 'ai/chat', 'secrets', 'secret-envs', 'integrations', 'integrations?uses=true', 'integrations/types', 'subnets', 'history'].map((u) => `/api/${u}`))
const KEPT_FOR = 10 * 60_000
const last = new Map<string, { text: string; data: unknown; at: number }>()
const asking = new Map<string, Promise<unknown>>()
let writes = 0

export const kept = (url: string) => KEPT.has(url)

/** What GET `url` answered last, to start with until the new answer is there. */
export function seen<T>(url: string): T | null {
  const l = last.get(url)
  return l && Date.now() - l.at < KEPT_FOR ? l.data as T : null
}

/** After every write; a login and a logout are writes too. */
export function forget() { last.clear(); asking.clear(); writes++; written.forEach((f) => f()) }

const written = new Set<() => void>()
/** Calls `f` after every write, until the returned function is called. */
export function onWrite(f: () => void) { written.add(f); return () => { written.delete(f) } }

const heard = new Map<string, Set<(data: unknown) => void>>()
/** Calls `f` with every answer of GET `url` that is kept, whoever asked, until the returned function is called. */
export function onAnswer<T>(url: string, f: (data: T) => void) {
  const all = heard.get(url) ?? new Set()
  heard.set(url, all.add(f as (data: unknown) => void))
  return () => { all.delete(f as (data: unknown) => void) }
}

/** Changes with every write: an answer asked for before one is not kept. */
export const age = () => writes

export function keep<T>(url: string, text: string, before: number): T {
  const old = last.get(url)
  const data = (old?.text === text ? old.data : JSON.parse(text)) as T
  if (before === writes) { last.set(url, { text, data, at: Date.now() }); heard.get(url)?.forEach((f) => f(data)) }
  return data
}

/** Several parts of a page asking for the same list at once share one request. */
export function shared<T>(url: string, ask: () => Promise<T>): Promise<T> {
  const there = asking.get(url)
  if (there) return there as Promise<T>
  const mine = ask().finally(() => { if (asking.get(url) === mine) asking.delete(url) })
  asking.set(url, mine)
  return mine
}
