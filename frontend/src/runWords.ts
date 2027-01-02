import groups from './jobActions.json'

/**
 * The words of the UI for what a run does and who started it. The engine's names (`deploy`, `apply`, `configure`)
 * stay in the CLI, the API and the YAML of a job; a person reads "Roll out", "Infrastructure only", "Software only"
 * and "Check" (docs/user-guide.md, glossary).
 */
const STEP_LABELS: Record<string, string> = Object.fromEntries(
  (groups as { actions: { id: string; label: string }[] }[]).flatMap((g) => g.actions.map((a) => [a.id, a.label])))

/** Actions that are no step of a job, or whose title reads better than the label in the picker. */
const WORDS: Record<string, string> = {
  deploy: 'Roll out', apply: 'Roll out', configure: 'Roll out', check: 'Check', plan: 'Plan', destroy: 'Destroy',
  'vm-restore': 'Restore', 'vm-rename': 'Rename', 'service-user': 'Move the login on', 'module-remove': 'Remove a module from', 'app-install': 'Install the app',
  'app-remove': 'Remove the app', power: 'Power', updates: 'Update check', upgrade: 'Upgrade',
}
/** The part of a rollout a run is limited to, as on the Rollout page. */
const ONLY: Record<string, string> = { apply: 'infrastructure only', configure: 'software only' }

/** Which of the modules a run or a job step is about (`part`, `only`, `app`), in words; '' for all of them. */
export function partText(o: Record<string, unknown> | undefined): string {
  if (o?.part === 'baseline') return 'baseline only'
  if (o?.part === 'own') return 'without the baseline'
  if (Array.isArray(o?.only) && o.only.length) return `only ${o.only.join(', ')}`
  return o?.app ? `only the app ${String(o.app)}` : ''
}

/** The label of a job step, as in the picker of the job editor. */
export const stepLabel = (action: string) => STEP_LABELS[action] ?? action

/** What an action is called: "Roll out" for `deploy`, "Machine backup" for `vm-backup`; an unknown one keeps its name. */
const actionWord = (action: string) => WORDS[action] ?? STEP_LABELS[action] ?? action

type Titled = { action: string; target?: string | null; job_def?: string | null; options?: Record<string, unknown> }
/** A run in a few words: "Roll out web01", "Roll out web01 (software only)", or the job's id for a job run. */
export const runTitle = (j: Titled) => {
  if (j.action === 'pipeline') return j.job_def ?? j.target ?? 'job'
  const several = Array.isArray(j.options?.machines) ? j.options.machines.map(String) : []
  const on = j.target ?? (several.length > 3 ? `${several.length} machines` : several.join(', '))
  const limits = partText(j.options) || ONLY[j.action]
  return `${actionWord(j.action)}${on ? ` ${on}` : ''}${limits ? ` (${limits})` : ''}`
}

const SOURCES: Record<string, string> = {
  ui: 'by hand', api: 'over the API', schedule: 'on schedule', hook: 'by webhook', cli: 'from the command line',
  rerun: 'rerun', resume: 'resumed', certificate: 'after a certificate renewal',
}
/** Who it was, without the prefix of the audit trail: `user:admin` is "admin", `token:ci` is "token ci". */
const person = (actor: string) => (actor.startsWith('user:') ? actor.slice(5) : actor.replace(/^token:/, 'token '))
/** How a run was started and by whom: "by hand, admin", "on schedule". */
export const startedBy = (j: { source: string; actor?: string | null }, sep = ', ') => {
  const how = SOURCES[j.source] ?? j.source
  const who = j.actor && j.actor !== 'user' && j.actor !== j.source ? person(j.actor) : ''
  return who ? `${how}${sep}${who}` : how
}

/** What a commit says, without the prefix of those Proxer makes itself. */
export const commitText = (subject: string) => subject.replace(/^proxer: /, '')
