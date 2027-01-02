import { fieldLabel } from '../changes'
import { stepLabel } from '../runWords'
import type { JobEvent, PipelineState } from '../types'

/** One thing that failed in a run: where (a machine, a connection, a certificate), at what, and the reason given. */
export type Failure = {
  where: string; what: string; why: string; at?: { stage: number; step: number; host: string | null }
  /** The step may fail (`continue_on_error`): this did not stop the run. */
  allowed?: boolean
}

type Ctx = { stage: number | null; step: number | null; host: string | null }
const str = (v: unknown) => (v === undefined || v === null ? '' : String(v))
/** The reason as the log gives it: the first line, and the last one when the first only announces it. */
function short(detail: string): string {
  const lines = detail.split('\n').map((l) => l.trim()).filter(Boolean)
  if (lines.length < 2) return lines[0] ?? ''
  return lines[0].endsWith(':') ? `${lines[0]} ${lines[lines.length - 1]}` : lines[0]
}
const CONNECTIONS: Record<string, string> = { dns: 'DNS', proxy: 'proxy hosts', nas: 'NAS', pbs: 'backup server' }

/** What one event says failed, or nothing. Only what the event itself states: no reason is made up. */
function fromEvent(e: JobEvent): Pick<Failure, 'where' | 'what' | 'why'> | null {
  const status = str(e.status)
  const vm = str(e.vm)
  switch (e.type) {
    case 'task':
      return status === 'failed' ? { where: vm, what: `${str(e.module)} · ${str(e.step)}`, why: short(str(e.detail)) } : null
    case 'change':  // Proxmox refused the machine, or its spec contradicts itself: the reason is the note
      return status === 'failed' ? { where: vm, what: ['on Proxmox', str(e.kind), fieldLabel(str(e.spec_field))].filter(Boolean).join(' · '), why: str(e.error) || str(e.note) } : null
    case 'vm': case 'host':
      return status === 'failed' || status === 'unreachable'
        ? { where: vm, what: status === 'unreachable' ? 'not reachable over SSH' : e.type === 'vm' ? 'on Proxmox' : 'software', why: str(e.error) } : null
    case 'vm-backup': return status === 'failed' ? { where: vm, what: 'backup', why: str(e.error) } : null
    case 'vm-restore': return status === 'failed' ? { where: vm, what: 'restore', why: str(e.error) } : null
    case 'restore-test':
      return status === 'failed' || status === 'error' ? { where: vm, what: status === 'error' ? 'restore test not carried out' : 'restore test', why: str(e.note) } : null
    case 'upgrade':
      return status === 'failed' ? { where: vm, what: e.part === 'stack' ? `upgrade · stack ${str(e.stack)}` : `upgrade · ${str(e.part)}`, why: short(str(e.error)) } : null
    case 'updates': return status === 'failed' ? { where: vm, what: 'update check', why: str(e.error) } : null
    case 'vulns': return status === 'failed' ? { where: vm, what: 'vulnerability scan', why: str(e.error) } : null
    case 'space':
      if (status === 'full') return { where: vm || 'Proxmox storages', what: `disk ${str(e.disk)}`, why: `${str(e.percent)}% used, over the limit` }
      return status === 'error' ? { where: vm || 'Proxmox storages', what: 'space check', why: str(e.error) } : null
    case 'certificate': return status === 'failed' ? { where: str(e.id), what: 'certificate', why: str(e.error) } : null
    case 'rollout':
      if (status === 'failed') return { where: str(e.pilot), what: 'staged update not started', why: str(e.reason) }
      return status === 'paused' ? { where: str(e.failed), what: 'staged update stopped here', why: ((e.problems as string[] | undefined) ?? []).join('; ') } : null
    case 'dns': case 'proxy': case 'nas': case 'pbs':
      return e.ok === false ? { where: str(e.integration), what: `${CONNECTIONS[e.type]} · ${str(e.mode)}`, why: str(e.error) } : null
    default: return null
  }
}

/**
 * Why a run failed, from its events: one row per machine (or connection, certificate) and step. In a job run each
 * row carries its step, so the page can open that part of the log. A step that failed and said nothing in an event
 * still gets a row, with the note of the step if there is one. What stopped the run comes first; the failures of
 * steps that may fail are marked and come after it.
 */
export function failures(events: JobEvent[], pipeline: PipelineState | null): Failure[] {
  const out: Failure[] = []
  const seen = new Set<string>()
  const stepName = (c: { stage: number; step: number }) => {
    const st = pipeline?.stages[c.stage]?.steps[c.step]
    return st ? st.name || stepLabel(st.action) : ''
  }
  for (const e of events) {
    const f = fromEvent(e)
    if (!f) continue
    const ctx = e.ctx as Ctx | undefined
    const at = ctx && ctx.stage !== null && ctx.step !== null ? { stage: ctx.stage, step: ctx.step, host: ctx.host ?? null } : undefined
    const key = `${at?.stage}/${at?.step}/${f.where}/${f.what}/${f.why}`
    if (seen.has(key)) continue
    seen.add(key)
    out.push({ ...f, what: at && stepName(at) ? `${stepName(at)}: ${f.what}` : f.what, at })
  }
  // what the pipeline marks as failed without an event that says why
  const told = (stage: number, step: number, host?: string) => out.some((f) => f.at?.stage === stage && f.at.step === step && (host === undefined || f.where === host || f.at.host === host))
  const notes = new Map<string, string>()
  for (const e of events) if (e.type === 'step_host' && e.status === 'failed' && e.note) notes.set(`${str(e.stage)}/${str(e.step)}/${str(e.host)}`, str(e.note))
  pipeline?.stages.forEach((stage, si) => stage.steps.forEach((st, sj) => {
    const failed = Object.entries(st.host_status ?? {}).filter(([, s]) => s === 'failed')
    for (const [host] of failed) {
      // the whole step in the log: what the step said before its machines (the Proxmox part) has no machine
      if (!told(si, sj, host)) out.push({ where: host, what: stepName({ stage: si, step: sj }), why: notes.get(`${si}/${sj}/${host}`) ?? '', at: { stage: si, step: sj, host: null } })
    }
    if (st.status === 'failed' && !failed.length && !told(si, sj)) out.push({ where: '', what: stepName({ stage: si, step: sj }), why: '', at: { stage: si, step: sj, host: null } })
  }))
  const allowed = (f: Failure) => {
    const st = f.at && pipeline?.stages[f.at.stage]?.steps[f.at.step]
    return !!st && (st.allowed_failure ?? (st.status === 'failed' && st.continue_on_error))
  }
  const marked = out.map((f) => (allowed(f) ? { ...f, allowed: true } : f))
  return [...marked.filter((f) => !f.allowed), ...marked.filter((f) => f.allowed)]
}

/**
 * The last word of the run itself: the line the log ends with when the run failed as a whole ("✘ …"), such as an
 * image that cannot be unpacked. "<action> finished with errors" says nothing the rows do not, so it is left out.
 */
export function lastWord(lines: string[]): string {
  for (let i = lines.length - 1; i >= Math.max(0, lines.length - 6); i--) {
    if (!lines[i].startsWith('✘ ')) continue
    const said = lines[i].slice(2).trim()
    return /^\S+ finished with errors$/.test(said) ? '' : said
  }
  return ''
}
