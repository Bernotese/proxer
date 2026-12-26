import groups from './jobActions.json'
import type { JobDefAction, PipelineStep } from './types'

export type ActionInfo = { id: JobDefAction; label: string; /** what it does, one line */ line: string; more?: string }

/** The actions of a job step in the groups of the picker. A new action is a line there (backend/tests/test_job_templates.py). */
export const ACTION_GROUPS = groups as { group: string; actions: ActionInfo[] }[]
export const actionInfo = (id: JobDefAction) => ACTION_GROUPS.flatMap((g) => g.actions).find((a) => a.id === id)

const EXTRA = { dns: ['record', 'machines'], proxy: ['host'], nas: ['share'], pbs: [] as string[] }
/** Actions on connections: the capability a connection needs for them, and its word in the UI. */
export const CONNECTION: Partial<Record<JobDefAction, { capability: string; word: string }>> = Object.fromEntries(
  ([['dns', 'dns', 'DNS'], ['proxy', 'proxy', 'proxy'], ['nas', 'nas', 'NAS'], ['pbs', 'backup', 'backup']] as const).flatMap(([prefix, capability, word]) => ['check', 'apply', ...EXTRA[prefix]].map((a) => [`${prefix}-${a}`, { capability, word }])),
)

export const newStep = (n = 1): PipelineStep => ({
  name: `step ${n}`, action: 'configure', hosts: { all: true, names: [], tags: [], exclude: [] }, modules: null, target: null, options: {}, continue_on_error: false,
})
