import { useEffect, useSyncExternalStore } from 'react'
import { api } from './api'
import { onSave } from './saveState'
import type { OpenChange, OpenChanges, OpenMachine } from './types'

/**
 * What is saved but not rolled out yet (GET /api/open-changes), one answer for the whole app: the bar on top of
 * every page and the rollout buttons read it. null = not known (still loading, or the question failed).
 */
let current: OpenChanges | null = null
let asked = 0
const listeners = new Set<() => void>()

export function setOpenChanges(next: OpenChanges | null) {
  if (JSON.stringify(next) === JSON.stringify(current)) return
  current = next
  for (const l of listeners) l()
}

export function loadOpenChanges() {
  const mine = ++asked
  return api.openChanges().then((r) => { if (mine === asked) setOpenChanges(r) })
    .catch(() => { if (mine === asked) setOpenChanges(null) })  // unknown is not "nothing to roll out"
}

const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }
export const useOpenChanges = () => useSyncExternalStore(subscribe, () => current)

const POLL_MS = 15000
/** Keeps the answer fresh, once in the shell: after every save, when `runs` changes (a run began or ended),
 *  and now and then for what others do. */
export function useOpenChangesWatch(runs: string) {
  useEffect(() => { loadOpenChanges() }, [runs])
  useEffect(() => {
    const off = onSave(() => { loadOpenChanges() })
    const timer = window.setInterval(() => { if (!document.hidden) loadOpenChanges() }, POLL_MS)
    return () => { off(); window.clearInterval(timer) }
  }, [])
}

const FIELDS: Record<string, string> = {
  memory_mb: 'memory', 'disk.size_gb': 'disk', on_boot: 'start on boot', ssh_keys: 'SSH keys', started: 'power', user: 'login',
}
const GUEST: Record<string, string> = { inputs: 'settings', module: 'new version', secret: 'new secret' }
const value = (v: unknown) => (v === true ? 'on' : v === false ? 'off' : v == null || v === '' ? 'none' : String(v))

/** One change in a few words: "cores 2 → 4", "nginx settings". */
export function changeText(c: OpenChange): string {
  if (c.area === 'guest' && c.module.startsWith('proxer-users')) return 'users'
  if (c.area === 'guest') return c.what === 'added' ? `add ${c.module}` : `${c.module} ${GUEST[c.what]}`
  const field = c.field.replace(/^networks\[(\d+)\].*/, (_, i) => `network card ${Number(i) + 1}`)
    .replace(/^disks\[(\d+)\].*/, (_, i) => `data disk ${Number(i) + 1}`)
    .replace(/^container\.volumes\[(.+)\].*/, 'volume $1')
  const name = FIELDS[c.field] ?? field
  return 'to' in c ? `${name} ${value(c.from)} → ${value(c.to)}` : name
}

const MAX = 3
/** What happens to one machine: "new", "removed", or its first changes. */
export function machineText(m: OpenMachine): string {
  if (m.kind !== 'changed') return m.kind
  const more = m.changes.length - MAX
  // never "and 1 more": the one more takes no more room than that
  const shown = more > 1 ? m.changes.slice(0, MAX) : m.changes
  return shown.map(changeText).join(', ') + (more > 1 ? ` and ${more} more` : '')
}
