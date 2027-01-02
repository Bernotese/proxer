import { fieldLabel } from '../changes'
import { plural } from '../hub'
import { stepLabel } from '../runWords'
import type { JobEvent, PipelineState } from '../types'
import type { Failure } from './runFailures'

/** One step of a run, from its events: when, where, what, how it ended and where its output is. */
export type RunStep = {
  key: string; t: number; vm: string; group: string; name: string
  status: 'ok' | 'changed' | 'done' | 'failed' | 'drift' | 'skipped' | 'running'
  seconds?: number; detail: string; n?: number; output?: boolean
  ctx?: { stage: number | null; step: number | null; host: string | null }
}
export const STEP_WORD: Record<RunStep['status'], string> = { ok: 'as wanted', changed: 'changed', done: 'done', failed: 'failed', drift: 'differs', skipped: 'skipped', running: 'running' }

const str = (v: unknown) => (v === undefined || v === null ? '' : String(v))
const ENDS: Record<string, RunStep['status']> = {
  ok: 'ok', unchanged: 'ok', succeeded: 'done', passed: 'done', done: 'done', changed: 'changed', applied: 'changed',
  failed: 'failed', partial: 'done', unreachable: 'failed', error: 'failed', drift: 'drift', skipped: 'skipped', running: 'running',
  checked: 'done', full: 'failed', healthy: 'done', untouched: 'skipped',
}
const WORK: Record<string, string> = { 'vm-backup': 'backup', 'vm-restore': 'restore', 'restore-test': 'restore test' }

function parts(e: JobEvent): Pick<RunStep, 'vm' | 'group' | 'name' | 'detail'> | null {
  const vm = str(e.vm)
  switch (e.type) {
    case 'task': case 'doing': return { vm, group: str(e.module), name: str(e.step), detail: str(e.detail) }
    case 'upgrade': return { vm, group: 'upgrade', name: e.part === 'stack' ? `stack ${str(e.stack)}` : str(e.part), detail: str(e.error) || str(e.note) }
    case 'command': return { vm, group: 'command', name: 'commands', detail: e.exit ? `exit code ${str(e.exit)}` : '' }
    case 'change': return { vm, group: 'Proxmox', name: [str(e.kind), fieldLabel(str(e.spec_field))].filter(Boolean).join(' · '), detail: str(e.error) || str(e.note) }
    case 'vm': return { vm, group: 'Proxmox', name: e.status === 'unchanged' ? 'already as in the spec' : 'machine', detail: str(e.error) }
    case 'host': return { vm, group: 'login', name: e.status === 'skipped' ? 'left alone' : e.status === 'unreachable' ? 'SSH' : 'software', detail: str(e.error) || str(e.note) }
    case 'image': return { vm: str(e.image), group: 'image', name: str(e.step), detail: e.vmid ? `VM ${str(e.vmid)}` : '' }
    case 'space': return { vm: vm || 'Proxmox storages', group: 'space check', name: 'disk space', detail: e.disk ? `${str(e.disk)}: ${str(e.percent)}% used` : str(e.error) }
    case 'updates': return { vm, group: 'updates', name: 'update check', detail: str(e.error) || str(e.note) }
    case 'vulns': return { vm, group: 'updates', name: 'vulnerability scan', detail: str(e.error) }
    case 'rollout_host': return { vm, group: 'staged update', name: 'health check', detail: e.status === 'untouched' ? 'not updated: the staged update stopped before it' : ((e.problems as string[] | undefined) ?? []).join('; ') }
    default: return WORK[e.type] ? { vm, group: WORK[e.type], name: WORK[e.type], detail: str(e.error) || str(e.note) } : null
  }
}

/** Every step in the order they ended; one that is still going stands at the end. */
export function runSteps(events: JobEvent[], running: boolean): RunStep[] {
  const ended = new Set(events.filter((e) => e.type !== 'doing' && typeof e.n === 'number').map((e) => e.n))
  const out: RunStep[] = []
  events.forEach((e, i) => {
    const what = parts(e)
    if (!what) return
    const n = typeof e.n === 'number' ? e.n : undefined
    if (e.type === 'doing' && (ended.has(n) || !running)) return
    const status = e.type === 'doing' ? 'running' : e.type === 'space' && e.status === 'ok' ? 'done' : ENDS[str(e.status)] ?? 'ok'
    if (status === 'running' && e.type !== 'doing') return  // "vm-backup running": its end follows, with the same words
    const seconds = typeof e.seconds === 'number' ? e.seconds : undefined
    out.push({
      ...what, key: n === undefined ? `e${i}` : `n${n}`, t: e.type === 'doing' ? e.t : e.t - (seconds ?? 0),
      status, seconds, n, output: !!e.output || e.type === 'doing', ctx: e.ctx as RunStep['ctx'],
    })
  })
  return out
}

export type StepGroup = { key: string; vm: string; group: string; steps: RunStep[] }
/** Steps that follow each other on the same machine and belong to the same module. */
export function stepGroups(steps: RunStep[]): StepGroup[] {
  const out: StepGroup[] = []
  for (const s of steps) {
    const last = out[out.length - 1]
    if (last && last.vm === s.vm && last.group === s.group) last.steps.push(s)
    else out.push({ key: s.key, vm: s.vm, group: s.group, steps: [s] })
  }
  return out
}

export type MachineResult = { name: string; status: 'ok' | 'changed' | 'failed' | 'drift' | 'skipped' | 'running' | 'open'; text: string; failures: Failure[] }

/**
 * What a job did on its machines without an event of its own (power, a step that left a machine alone): the job knows how
 * each of its steps ended on each machine, and that counts when the step itself said nothing about it.
 */
export function silentSteps(steps: RunStep[], events: JobEvent[], pipeline: PipelineState | null): RunStep[] {
  const said = new Set(steps.map((s) => `${s.ctx?.stage}/${s.ctx?.step}/${s.vm}`))
  return (pipeline?.stages ?? []).flatMap((stage, si) => stage.steps.flatMap((st, sj) => Object.entries(st.host_status ?? {}).flatMap(([vm, ended]): RunStep[] => {
    if ((ended !== 'succeeded' && ended !== 'skipped') || said.has(`${si}/${sj}/${vm}`)) return []
    const e = events.findLast((x) => x.type === 'step_host' && x.stage === si && x.step === sj && x.host === vm)
    return [{ key: `h${si}/${sj}/${vm}`, t: e?.t ?? 0, vm, group: 'job', name: st.name || stepLabel(st.action), status: ended === 'succeeded' ? 'done' : 'skipped', detail: str(e?.note), ctx: { stage: si, step: sj, host: vm } }]
  })))
}

/**
 * The run in one line per machine: failed with the reason, or how much was changed. `machines`: those the run is about, so
 * one it never came to is there too. What fails without a machine (a connection, a certificate) has a line as well.
 * `silent`: the run ended well and is no job, so a machine nothing is recorded for (switched on or off) is done.
 */
export function machineResults(steps: RunStep[], failed: Failure[], machines: string[] | null | undefined, running: boolean, silent = false): MachineResult[] {
  const names = [...new Set([...machines ?? [], ...steps.map((s) => s.vm), ...failed.map((f) => f.where)])].filter(Boolean)
  return names.map((name) => {
    const mine = steps.filter((s) => s.vm === name)
    const bad = failed.filter((f) => f.where === name)
    const n = (s: RunStep['status']) => mine.filter((x) => x.status === s).length
    const counts = [n('changed') && `${n('changed')} changed`, [...new Set(mine.filter((s) => s.status === 'done').map((s) => s.name))].join(', '), n('drift') && plural(n('drift'), 'difference'), n('ok') && `${n('ok')} as wanted`].filter(Boolean).join(', ')
    const at = mine.find((s) => s.status === 'running')
    if (bad.length) return { name, status: 'failed', text: counts, failures: bad }
    if (at) return { name, status: 'running', text: `${at.group} · ${at.name}`, failures: [] }
    if (n('skipped') && !counts) return { name, status: 'skipped', text: mine.find((s) => s.status === 'skipped')!.detail || 'left alone', failures: [] }
    if (!mine.length && silent) return { name, status: 'changed', text: '', failures: [] }
    if (!mine.length) return { name, status: 'open', text: running ? 'not its turn yet' : 'nothing recorded for it', failures: [] }
    return { name, status: n('changed') || n('done') ? 'changed' : n('drift') ? 'drift' : 'ok', text: counts, failures: [] }
  })
}
