import type { Job } from '../types'
import { runTitle, startedBy, stateWord } from './jobUtils'

export const RUN_FILTERS = ['all', 'going', 'waiting', 'failed'] as const
export type RunFilter = (typeof RUN_FILTERS)[number]

/** Not ended: it runs or waits. */
export const isGoing = (j: Job) => j.status === 'running' || j.status === 'queued'

/** Every word of the search has to be somewhere: in the title, the job, who or what started it, or the id. */
export function matchesRun(j: Job, filter: RunFilter, q: string): boolean {
  if (filter === 'going' ? !isGoing(j) || j.waiting : filter === 'waiting' ? !j.waiting : filter === 'failed' && j.status !== 'failed') return false
  const machines = Array.isArray(j.options?.machines) ? j.options.machines : []  // the title only counts many
  const hay = [runTitle(j), ...machines, j.action, j.job_def, startedBy(j), j.source, j.actor, stateWord(j), j.id].filter(Boolean).join(' ').toLowerCase()
  return q.toLowerCase().split(/\s+/).every((w) => hay.includes(w))
}

const DAY: Intl.DateTimeFormatOptions = { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' }

/** The runs under the day they started, in the order they come in. */
export const runsByDay = (runs: Job[], now = new Date()) => byDay(runs, (j) => j.started ?? j.created, now)

/** Things under the day they happened (`time`: seconds), in the order they come in. */
export function byDay<T>(items: T[], time: (item: T) => number, now = new Date()): [string, T[]][] {
  const today = now.toDateString()
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1).toDateString()
  const out: [string, T[]][] = []
  for (const j of items) {
    const d = new Date(time(j) * 1000)
    const name = d.toDateString() === today ? 'Today' : d.toDateString() === yesterday ? 'Yesterday' : d.toLocaleDateString(undefined, DAY)
    const last = out[out.length - 1]
    if (last?.[0] === name) last[1].push(j)
    else out.push([name, [j]])
  }
  return out
}
