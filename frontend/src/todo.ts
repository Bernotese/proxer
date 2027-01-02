import type { Tone } from './components/ui'
import type { AppOut, AppState, MachineState, ServiceMachine, UpdateReport } from './types'
import type { MachineItem } from './pages/machineItems'
import { appHref, waitingVersion } from './apps'

/** One thing a person should do about a machine or an app: in a few words, and where it is done. `title`: why. */
export type Todo = { key: string; tone: Tone; text: string; href: string; title?: string }

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`
/** A sentence of the API that goes on after a label, as one of its own. */
export const sentence = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

/** Pending package and container image updates of one machine. */
export const pendingUpdates = (r?: UpdateReport) => (r?.summary && !r.error ? r.summary.packages + r.summary.images_outdated + (r.summary.images_newer ?? 0) : 0)

/** The reboot a machine waits for, as the server worked it out (states.py); null when it waits for none or a run is at it. */
export const rebootDue = (s?: MachineState | AppState) => (s && 'restart' in s && !s.busy ? s.restart : null)

const at = (path: string, name: string) => `#/${path}/${encodeURIComponent(name)}`

/** What the state of a machine or an app asks for. Nothing while a run works on it. */
function fromState(s: MachineState | AppState | undefined, page: string, rollout: string, host: boolean): Todo[] {
  if (!s || s.busy) return []
  const title = s.reason ? sentence(s.reason) : undefined
  switch (s.state) {
    case 'incomplete': return [{ key: 'state', tone: 'bad', text: 'finish the rollout', href: page, title }]
    case 'no_access': return [{ key: 'state', tone: 'bad', text: host ? 'check the connection' : 'repair the login', href: page, title }]
    case 'new': return [{ key: 'state', tone: 'warn', text: host ? 'connect' : 'roll out', href: host ? page : rollout, title }]
    case 'changes': return [{ key: 'state', tone: 'warn', text: s.changes ? plural(s.changes, 'change') : 'changes', href: rollout, title: 'Saved, not rolled out' }]
    case 'unmanaged': return [{ key: 'state', tone: 'off', text: 'hand over', href: page, title }]
    default: return []
  }
}

/**
 * Everything a person should do about a machine, worst first. The state beside it says how the machine is, this says what
 * there is to do: the same thing is never only in the other one. `services`: its checks, `backup`: what backupText says,
 * `full`: the names of its disks that are almost full.
 */
export function machineTodos(m: MachineItem, x: { services?: ServiceMachine; backup?: { text: string; tone: string }; full?: string[] } = {}): Todo[] {
  const out = fromState(m.own, m.href, at('rollout', m.name), m.kind === 'host')
  const due = rebootDue(m.own)
  // Its own page has the button, unless another state comes first there. A host is rebooted from the page Updates, which says what goes
  // down with it
  if (due) out.push({ key: 'reboot', tone: 'warn', text: 'reboot', href: m.kind === 'host' || (due.updates && m.own!.state !== 'restart') ? '#/updates' : m.href, title: sentence(due.reason) })
  const down = x.services?.checks.filter((c) => c.status === 'failed') ?? []
  if (down.length) out.push({ key: 'services', tone: 'bad', text: `${plural(down.length, 'service')} down`, href: m.href, title: down.map((c) => c.name).join(', ') })
  if (x.full?.length) out.push({ key: 'space', tone: 'warn', text: 'disk almost full', href: '#/storage', title: x.full.join(', ') })
  if (x.backup?.tone) out.push({ key: 'backup', tone: x.backup.tone as Tone, text: x.backup.text.startsWith('backup ') && x.backup.tone === 'warn' ? 'backup overdue' : x.backup.text, href: '#/backups', title: x.backup.text })
  const s = m.report?.summary, n = pendingUpdates(m.report)
  if (m.report?.error && !m.report.skipped) out.push({ key: 'updates', tone: 'warn', text: 'update check failed', href: '#/updates', title: m.report.error })
  else if (n > 0) {
    const images = s!.images_outdated + (s!.images_newer ?? 0)
    out.push({ key: 'updates', tone: s!.security ? 'bad' : 'warn', text: plural(n, 'update'), href: '#/updates',
      title: `${plural(s!.packages, 'package')}${s!.security ? `, ${s!.security} security` : ''}, ${plural(images, 'container image')}` })
  }
  if (m.drift > 0) out.push({ key: 'drift', tone: 'drift', text: `${m.drift} drift`, href: at('rollout/~drift', m.name), title: 'Differences between spec and reality: see them and decide' })
  else if (m.tone === 'warn' && m.hint) out.push({ key: 'power', tone: 'warn', text: m.hint, href: m.href })
  return worst(out)
}

/** The same for an app. `offered`: a newer version of its template in the hub. */
export function appTodos(a: AppOut, own?: AppState, offered?: string | null): Todo[] {
  const page = appHref(a.app.id), waits = waitingVersion(a), newer = a.update ?? offered
  const out = fromState(own, page, page, false).map((t) => (own!.state === 'new' ? { ...t, text: 'install' } : own!.state === 'incomplete' ? { ...t, text: 'finish the installation' } : t))
  const down = a.running && !own?.busy ? a.checks.filter((c) => c.status === 'failed') : []
  if (a.problem) out.push({ key: 'problem', tone: 'bad', text: 'settle the problem', href: page, title: a.problem })
  if (down.length) out.push({ key: 'services', tone: 'bad', text: `${plural(down.length, 'service')} down`, href: page, title: down.map((c) => c.name).join(', ') })
  if (newer) out.push({ key: 'version', tone: 'warn', text: `version ${newer} is there`, href: page })
  else if (waits) out.push({ key: 'version', tone: 'warn', text: `${waits} not installed`, href: page })
  return worst(out)
}

const ORDER: Partial<Record<Tone, number>> = { bad: 0, warn: 1, drift: 2 }
const worst = (list: Todo[]) => list.sort((a, b) => (ORDER[a.tone] ?? 3) - (ORDER[b.tone] ?? 3))
/** For the order of a list: 0 something is wrong, 1 something is to be done, 2 drift, 3 nothing. */
export const urgency = (list: Todo[]) => Math.min(3, ...list.map((t) => ORDER[t.tone] ?? 3))
