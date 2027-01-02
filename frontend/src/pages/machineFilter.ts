import { STATE } from '../states'
import type { StateId, UpdateReport } from '../types'

/**
 * The filter of the Machines page: a search text plus the status counters used as switches.
 * `state` is an LED tone of liveState() (`ok` running, `off` stopped, `busy`, `warn` not as specified, `bad` unknown,
 * `none` not created or without status) or, for a host, `up` connected, `away` not connected, `lost` last check failed; one
 * at a time. `is` is the one state of src/states.ts; `restart` are all that wait for a
 * reboot, whatever their state. `drift`, `updates` and `kind` add to it.
 * Everything that is set must match.
 */
export type MachineKind = 'vm' | 'container' | 'host'
export interface MachineFilter { q: string; kind: MachineKind | null; state: string | null; is: StateId | null; drift: boolean; updates: boolean }
export const NO_FILTER: MachineFilter = { q: '', kind: null, state: null, is: null, drift: false, updates: false }

/** What the filter looks at, per machine. */
export interface MachineFacts { name: string; kind: MachineKind; ips: string[]; vmid: number | null; tags: string[]; state: string; is?: StateId; reboot?: boolean; drift: number; updates: boolean }

export const isFiltered = (f: MachineFilter) => f.q.trim() !== '' || f.kind !== null || f.state !== null || f.is !== null || f.drift || f.updates

/** Does this machine have something on the Updates page: packages or outdated images. A reboot is a filter of its own. */
export function hasUpdates(report: UpdateReport | undefined): boolean {
  const s = report?.summary
  return !!s && !report?.error && s.packages + s.images_outdated + (s.images_newer ?? 0) > 0
}

/**
 * Every word of the search must be found in the name, an IP address, the VM ID or a tag (case does not matter).
 * `#prod` looks at tags only, a number matches a VM ID that starts with it.
 */
export function matchesSearch(m: MachineFacts, q: string): boolean {
  const tags = m.tags.map((t) => t.toLowerCase())
  return q.toLowerCase().split(/\s+/).filter(Boolean).every((word) => {
    if (word.startsWith('#')) return tags.some((t) => t.includes(word.slice(1)))
    return m.name.toLowerCase().includes(word) || m.ips.some((ip) => ip.includes(word))
      || (m.vmid !== null && String(m.vmid).startsWith(word)) || tags.some((t) => t.includes(word))
  })
}

/** A machine with open changes may wait for a reboot too. */
export const isIn = (m: Pick<MachineFacts, 'is' | 'reboot'>, is: StateId) => (is === 'restart' ? !!m.reboot : m.is === is)

export const matches = (m: MachineFacts, f: MachineFilter) =>
  (f.kind === null || m.kind === f.kind) && (f.state === null || m.state === f.state) && (f.is === null || isIn(m, f.is)) && (!f.drift || m.drift > 0) && (!f.updates || m.updates) && matchesSearch(m, f.q)

// Kept for the browser tab, so the filter is still there after a look into a machine, a run or another page.
const KINDS: MachineKind[] = ['vm', 'container', 'host']
const KEY = 'proxer.machines.filter'
export function loadFilter(): MachineFilter {
  try {
    const f = JSON.parse(window.sessionStorage.getItem(KEY) ?? 'null')
    if (!f || typeof f !== 'object') return NO_FILTER
    return { q: typeof f.q === 'string' ? f.q : '', kind: KINDS.includes(f.kind) ? f.kind : null, state: typeof f.state === 'string' ? f.state : null, is: f.is in STATE ? f.is : null, drift: f.drift === true, updates: f.updates === true }
  } catch { return NO_FILTER } // no storage (private mode) or not JSON: start without a filter
}
export function saveFilter(f: MachineFilter) {
  try {
    if (isFiltered(f)) window.sessionStorage.setItem(KEY, JSON.stringify(f)); else window.sessionStorage.removeItem(KEY)
  } catch { /* no storage: the filter lives as long as the page */ }
}
