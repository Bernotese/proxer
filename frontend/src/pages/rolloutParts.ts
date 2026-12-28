import { changeText } from '../openChanges'
import type { AppOut, Change, JobAction, MachineState, OpenChange, OpenChanges, States } from '../types'

/**
 * The top of the Rollout page without its looks: what is open, sorted into the baseline, the apps and the machines
 * themselves, and which runs a selection of it takes.
 */
export type BaselinePart = { machines: string[]; outdated: string[]; what: string[] }
/** `why`: why it cannot be picked here. `needs`: a machine that is not there yet and has to be made first. */
export type AppPart = { id: string; name: string; machine: string; text: string; bad: boolean; why: string; needs: string | null }
export type MachinePart = {
  name: string; type: 'vm' | 'container' | 'host'; kind: 'new' | 'changed' | 'removed' | 'incomplete'
  text: string; bad: boolean; infra: boolean; guest: boolean; why: string
}
export type Parts = { baseline: BaselinePart; apps: AppPart[]; machines: MachinePart[] }
export type Picked = { baseline: Set<string>; apps: Set<string>; machines: Set<string> }
export type PartRun = { action: JobAction; target: string | null; options: Record<string, unknown> }

const LOCKED: Record<string, string> = {
  replace: 'would be destroyed and built again', destroy: 'would be destroyed', error: 'the plan has an error',
}
const uniq = (list: string[]) => [...new Set(list)]
const partOf = (c: OpenChange) => (c.area === 'proxmox' ? 'own' : c.part ?? 'own')

/** `changes`: the live plan, for the machines a click must not start (rebuilt, destroyed, an error). */
export function partsOf(open: OpenChanges | null, states: States | null, apps: AppOut[], changes: Change[]): Parts {
  const locked = (name: string) => LOCKED[changes.find((c) => c.vm === name && c.kind in LOCKED)?.kind ?? ''] ?? ''
  const state = (name: string): MachineState | undefined => states?.machines.find((m) => m.name === name)
  const list = open?.machines ?? []
  const fresh = new Set(list.filter((m) => m.kind === 'new').map((m) => m.name))

  const machines: MachinePart[] = []
  for (const m of list) {
    const s = state(m.name)
    const stuck = s?.state === 'incomplete' || s?.state === 'no_access' ? s.reason : ''
    if (m.kind !== 'changed') {
      machines.push({
        name: m.name, type: m.type, kind: m.kind, bad: !!stuck, infra: true, guest: m.kind === 'new',
        text: stuck || (m.kind === 'new' ? 'is created and set up, with the baseline' : 'no longer in the spec'),
        why: m.kind === 'removed' ? 'destroying it is confirmed below' : locked(m.name),
      })
      continue
    }
    const own = m.changes.filter((c) => partOf(c) === 'own')
    if (!own.length) continue
    machines.push({
      name: m.name, type: m.type, kind: 'changed', bad: !!stuck, text: [own.map(changeText).join(', '), stuck].filter(Boolean).join(' · '),
      infra: own.some((c) => c.area === 'proxmox'), guest: own.some((c) => c.area === 'guest'), why: locked(m.name),
    })
  }
  // what a run left unfinished although nothing of the spec is open, such as a service that was not restarted
  for (const s of states?.machines ?? []) {
    if (s.state === 'incomplete' && !list.some((m) => m.name === s.name))
      machines.push({ name: s.name, type: s.kind, kind: 'incomplete', bad: true, infra: false, guest: true, text: s.reason, why: locked(s.name) })
  }

  const rows: AppPart[] = []
  for (const a of apps) {
    const s = states?.apps.find((x) => x.id === a.app.id)
    if (!s || !['new', 'changes', 'incomplete'].includes(s.state)) continue
    rows.push({
      id: s.id, name: a.name, machine: s.machine, bad: s.state === 'incomplete',
      text: s.reason || (s.state === 'new' ? 'is not installed yet' : 'has changes'), why: a.problem, needs: fresh.has(s.machine) ? s.machine : null,
    })
  }
  const base = open?.baseline ?? { machines: [], outdated: [] }
  return {
    baseline: { ...base, what: uniq(list.flatMap((m) => m.changes.filter((c) => partOf(c) === 'baseline').map(changeText))) },
    apps: rows, machines,
  }
}

/** What is ticked at first: all that is open and can be rolled out from here. */
export const firstPick = (p: Parts): Picked => ({
  baseline: new Set(p.baseline.outdated),
  machines: new Set(p.machines.filter((m) => !m.why).map((m) => m.name)),
  apps: new Set(p.apps.filter((a) => !a.why && !(a.needs && p.machines.find((m) => m.name === a.needs)?.why)).map((a) => a.id)),
})

export const isEmpty = (p: Picked) => !p.baseline.size && !p.apps.size && !p.machines.size

/** The runs of a selection in their order: what makes a machine first, then the baseline, its own parts and the apps. */
export function runsFor(p: Parts, picked: Picked): PartRun[] {
  const chosen = p.machines.filter((m) => !m.why && picked.machines.has(m.name))
  const names = (test: (m: MachinePart) => boolean) => chosen.filter(test).map((m) => m.name)
  const out: PartRun[] = []
  const add = (action: JobAction, machines: string[], options: Record<string, unknown> = {}) => {
    if (machines.length) out.push({ action, target: null, options: { ...options, machines } })
  }
  const whole = names((m) => m.kind === 'new' || m.kind === 'incomplete')
  add('deploy', whole)
  add('configure', p.baseline.machines.filter((n) => picked.baseline.has(n) && !whole.includes(n)), { part: 'baseline' })
  add('apply', names((m) => m.kind === 'changed' && m.infra && !m.guest))
  add('deploy', names((m) => m.kind === 'changed' && m.infra && m.guest), { part: 'own' })
  add('configure', names((m) => m.kind === 'changed' && !m.infra), { part: 'own' })
  for (const a of p.apps) if (!a.why && picked.apps.has(a.id)) out.push({ action: 'app-install', target: a.id, options: {} })
  return out
}

/** The same selection only compared. A machine that is not there yet has nothing to compare, and what changes on Proxmox is in the plan. */
export function checksFor(p: Parts, picked: Picked): PartRun[] {
  const out: PartRun[] = []
  const add = (machines: string[], options: Record<string, unknown>) => {
    if (machines.length) out.push({ action: 'check', target: null, options: { ...options, machines } })
  }
  const chosen = p.machines.filter((m) => !m.why && m.guest && picked.machines.has(m.name))
  const whole = chosen.filter((m) => m.kind === 'incomplete').map((m) => m.name)
  add(whole, {})
  add(p.baseline.machines.filter((n) => picked.baseline.has(n) && !whole.includes(n)), { part: 'baseline' })
  add(chosen.filter((m) => m.kind === 'changed').map((m) => m.name), { part: 'own' })
  for (const a of p.apps) if (!a.why && !a.needs && picked.apps.has(a.id)) out.push({ action: 'check', target: null, options: { app: a.id } })
  return out
}
