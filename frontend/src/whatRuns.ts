import type { Look } from './components/looks'
import { describeCron } from './pages/jobUtils'
import type { RunsBy, RunsJob } from './types'

export const RUNS_LOOK: Record<'apps' | 'modules' | 'dns' | 'proxy' | 'nas' | 'backup' | 'jobs', Look> = {
  apps: ['grid', 'pink'], modules: ['modules', 'blue'], dns: ['globe', 'purple'], proxy: ['router', 'purple'], nas: ['database', 'coral'], backup: ['disc', 'coral'], jobs: ['jobs', 'pink'],
}

/** Entries with the same origin together, so that it is said once. */
export function byOrigin<T extends { by: RunsBy }>(entries: T[]): { by: RunsBy; list: T[] }[] {
  const groups = new Map<string, { by: RunsBy; list: T[] }>()
  for (const e of entries) {
    const key = `${e.by.kind} ${e.by.id}`
    const g = groups.get(key)
    if (g) g.list.push(e); else groups.set(key, { by: e.by, list: [e] })
  }
  return [...groups.values()]
}

export const whenRuns = (j: RunsJob) => (!j.enabled ? 'switched off' : j.schedules.length ? j.schedules.map(describeCron).join(', ') : 'without a schedule')
