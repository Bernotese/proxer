import { moduleKey } from '../modules'
import { partText, runTitle } from '../runWords'
import { stampOf } from '../time'
import type { Drift, DnsRecordOpts, HostScope, Job, JobDef, JobEvent, PipelineState, PipelineStep, NasFolder, PbsKeep, ProxyHostOpts } from '../types'

// --- status helpers --------------------------------------------------------------------------------
/** Run, stage, step and host states in the status language of docs/ui-design.md (lamp + word). */
export type RunTone = 'ok' | 'bad' | 'busy' | 'warn' | 'off' | 'none'
export const tone = (s?: string): RunTone =>
  s === 'succeeded' || s === 'nothing to do' ? 'ok' : s === 'failed' ? 'bad' : s === 'running' || s === 'queued' ? 'busy'
    : s === 'skipped' || s === 'with notes' ? 'warn' : s === 'cancelled' || s === 'waiting' ? 'off' : 'none'
export const when = (t?: number | null) => stampOf(t)
/** The time of day of a line in a log. */
export const clock = (t?: number | null) => (t ? new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : '')
export const ago = (t?: number | null) => {
  if (!t) return '—'
  const s = Math.max(0, Date.now() / 1000 - t)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}
/** The next time, from now: "in 5 h". */
export const until = (t?: number | null) => {
  if (!t) return ''
  const s = Math.max(0, t - Date.now() / 1000)
  return s < 3600 ? `in ${Math.max(1, Math.round(s / 60))} min` : s < 129600 ? `in ${Math.round(s / 3600)} h` : `in ${Math.round(s / 86400)} days`
}
export const duration = (a?: number | null, b?: number | null) => {
  if (!a) return '—'
  const s = Math.max(0, Math.round((b ?? Date.now() / 1000) - a))
  return s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`
}
const ENDED: Record<string, string> = { notes: 'with notes', nothing: 'nothing to do' }
/** The word for a run's state: one in the queue is `waiting`, not started yet; one that ended says how. */
export const stateWord = (j: Job) => (j.waiting ? 'waiting' : ENDED[j.outcome ?? ''] ?? j.status)
/** It waits, or ended while it waited: there is no start and no duration to show. */
export const neverStarted = (j: Job) => !!j.waiting || !!j.never_started
export const waitText = (j: Job) => `waits for ${j.waits_for ? runTitle(j.waits_for) : j.waits_why ? 'a free slot' : 'another run'}${j.waits_why ? ` (${j.waits_why})` : ''}`
export { runTitle, startedBy } from '../runWords'

// --- cron ------------------------------------------------------------------------------------------
const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const PRESETS: Record<string, string> = { '@hourly': '0 * * * *', '@daily': '0 3 * * *', '@weekly': '0 4 * * 0', '@monthly': '0 4 1 * *' }
const pad = (n: string) => n.padStart(2, '0')

/** A cron expression in words, for the common shapes; anything else comes back as is. */
export function describeCron(expr: string): string {
  const e = PRESETS[expr.trim()] ?? expr.trim()
  const f = e.split(/\s+/)
  if (f.length !== 5) return expr
  const [m, h, d, mo, w] = f
  const num = (x: string) => /^\d+$/.test(x)
  const at = num(m) && num(h) ? `at ${pad(h)}:${pad(m)}` : ''
  if (/^\*\/\d+$/.test(m) && h === '*' && d === '*' && mo === '*' && w === '*') return `every ${m.slice(2)} minutes`
  if (m === '*' && h === '*' && d === '*' && mo === '*' && w === '*') return 'every minute'
  if (num(m) && h === '*' && d === '*' && mo === '*' && w === '*') return `every hour at :${pad(m)}`
  if (num(m) && /^\*\/\d+$/.test(h) && d === '*' && mo === '*' && w === '*') return `every ${h.slice(2)} hours at :${pad(m)}`
  if (at && d === '*' && mo === '*' && w === '*') return `daily ${at}`
  if (at && d === '*' && mo === '*' && num(w)) return `every ${DAYS[Number(w)] ?? w} ${at}`
  if (at && d === '*' && mo === '*' && w === '1-5') return `weekdays ${at}`
  if (at && num(d) && mo === '*' && w === '*') return `monthly on day ${d} ${at}`
  return expr
}

// --- host scope ------------------------------------------------------------------------------------
export function scopeText(h: HostScope): string {
  const parts: string[] = []
  if (h.all) parts.push('all machines')
  if (h.names.length) parts.push(h.names.join(', '))
  if (h.tags.length) parts.push(h.tags.map((t) => `#${t}`).join(' '))
  const base = parts.join(' + ') || 'no hosts'
  return h.exclude.length ? `${base} except ${h.exclude.join(', ')}` : base
}

/** The retention numbers in the order and words of the UI. */
export const KEEP: [keyof PbsKeep, string][] = [['last', 'newest'], ['daily', 'days'], ['weekly', 'weeks'], ['monthly', 'months'], ['yearly', 'years']]
export const KEEP_DEFAULT: PbsKeep = { last: 0, daily: 7, weekly: 4, monthly: 3, yearly: 0 }
export const keepText = (k: Partial<PbsKeep>) => KEEP.filter(([n]) => (k[n] ?? 0) > 0).map(([n, w]) => `${k[n]} ${w}`).join(', ')

/** A DNS record in one line: "nas points to 192.168.1.10 on pihole". */
export const recordText = (r: DnsRecordOpts, conn?: string | null) => `${r.name || 'no name yet'} points to ${r.vm || r.value || '?'}${conn ? ` on ${conn}` : ''}`
/** A proxy host in one line: "git.lab.example leads to git:3000 on npm". */
export const hostText = (h: ProxyHostOpts, conn?: string | null) => `${h.domains?.join(', ') || 'no domain yet'} leads to ${h.vm || h.forward_host || '?'}:${h.forward_port ?? '?'}${conn ? ` on ${conn}` : ''}`

/** A folder on the NAS in one line: "/mnt/tank/media on nas, NFS for web01, SMB as Media". */
export function folderText(f: NasFolder, nas?: string | null): string {
  const who = f.nfs && (f.nfs.everyone ? ['everyone'] : [...f.nfs.machines ?? [], ...f.nfs.clients ?? [], ...f.nfs.networks ?? []])
  return [`${f.path || 'no folder yet'}${nas ? ` on ${nas}` : ''}`, who && `NFS for ${who.join(', ') || 'nobody yet'}`, f.smb && `SMB as ${f.smb.name || '?'}`].filter(Boolean).join(', ')
}

const SCOPED = new Set(['configure', 'check', 'updates', 'upgrade', 'power', 'apply', 'deploy', 'service-check', 'space-check', 'vm-backup', 'restore-test', 'command'])
export function stepDetail(s: PipelineStep): string {
  const bits: string[] = []
  if (SCOPED.has(s.action)) bits.push(scopeText(s.hosts))
  if (s.action === 'space-check') bits.push(`${s.options?.storages === false ? '' : 'storages of Proxmox · '}warns at ${String(s.options?.max_used ?? 85)}%`)
  if (s.action === 'vm-backup' && s.options?.storage) bits.push(`to ${String(s.options.storage)}`)
  if (s.action === 'restore-test' && s.options?.count) bits.push(`${String(s.options.count)} at a time`)
  if (s.action === 'nas-share') bits.push(folderText(s.options as NasFolder, s.target))
  if (s.action === 'dns-record') bits.push(recordText(s.options as DnsRecordOpts, s.target))
  if (s.action === 'dns-machines') bits.push(`${scopeText(s.hosts)}${s.target ? ` on ${s.target}` : ''}`)
  if (s.action === 'proxy-host') bits.push(hostText(s.options as ProxyHostOpts, s.target))
  if (s.action === 'pbs-apply' && s.options?.keep) bits.push(`keeps ${keepText(s.options.keep as Partial<PbsKeep>)}`)
  if (s.action === 'command') bits.push(String(s.options?.run ?? '').trim().split('\n')[0].slice(0, 80) || 'no commands yet')
  if (s.action === 'http') bits.push(`${String(s.options?.method ?? 'GET')} ${String(s.options?.url ?? '')}`.trim())
  if (s.action === 'wait') bits.push(`until ${s.options?.url ? String(s.options.url) : `${String(s.options?.host ?? '?')}, port ${String(s.options?.port ?? '?')}`} answers`)
  if (s.action === 'image-build') bits.push(s.target || 'every image')
  if (s.action === 'certificate') bits.push(s.target || 'every certificate that is due')
  if (s.modules) bits.push(s.modules.length ? `modules: ${s.modules.map(moduleKey).join(', ')}` : 'no modules')
  else if (['configure', 'check', 'deploy'].includes(s.action)) bits.push(partText(s.options) || "each machine's own modules")
  return bits.join(' · ')
}

// --- pipeline state from events (same rules as Job._track in jobs.py) ------------------------------
export function applyEvent(p: PipelineState | null, ev: JobEvent): PipelineState | null {
  if (ev.type === 'pipeline') {
    const stages = (ev.stages as { name: string; steps: Omit<PipelineState['stages'][0]['steps'][0], 'status' | 'host_status'>[] }[]) ?? []
    return {
      name: String(ev.name ?? ''),
      stages: stages.map((s) => ({
        name: s.name, status: 'pending',
        steps: s.steps.map((st) => ({ ...st, status: 'pending', host_status: Object.fromEntries(st.hosts.map((h) => [h, 'pending'])) })),
      })),
    }
  }
  if (!p || !['stage', 'step', 'step_host'].includes(ev.type)) return p
  const si = Number(ev.stage), sj = Number(ev.step)
  const stages = p.stages.map((s, i) => {
    if (i !== si) return s
    if (ev.type === 'stage') return { ...s, status: String(ev.status) }
    return {
      ...s,
      steps: s.steps.map((st, j) => {
        if (j !== sj) return st
        if (ev.type === 'step') {
          return { ...st, status: String(ev.status), ...(ev.started ? { started: Number(ev.started) } : {}),
            ...(ev.finished ? { finished: Number(ev.finished) } : {}), ...('allowed_failure' in ev ? { allowed_failure: !!ev.allowed_failure } : {}) }
        }
        return { ...st, host_status: { ...st.host_status, [String(ev.host)]: String(ev.status) } }
      }),
    }
  })
  return { ...p, stages }
}

// --- the graph ---------------------------------------------------------------------------------------
export type Sel = { stage: number; step: number; host?: string | null } | null
export type GraphStep = {
  name: string; action: string; status?: string; detail?: string; hosts?: string[]
  host_status?: Record<string, string>; allowed_failure?: boolean; continue_on_error?: boolean
  started?: number; finished?: number
}
export type GraphStage = { name: string; status?: string; steps: GraphStep[] }

export function graphFromDef(jd: JobDef): GraphStage[] {
  return jd.stages.map((s) => ({
    name: s.name,
    steps: s.steps.map((st) => ({ name: st.name, action: st.action, detail: stepDetail(st), continue_on_error: st.continue_on_error })),
  }))
}

export function graphFromState(p: PipelineState): GraphStage[] {
  return p.stages.map((s) => ({
    name: s.name, status: s.status,
    steps: s.steps.map((st) => ({
      name: st.name, action: st.action, status: st.status, hosts: Object.keys(st.host_status ?? {}),
      host_status: st.host_status, allowed_failure: st.allowed_failure, continue_on_error: st.continue_on_error,
      started: st.started, finished: st.finished,
      detail: st.modules ? `modules: ${st.modules.join(', ') || '–'}` : undefined,
    })),
  }))
}

/** Stages as columns, steps as boxes, hosts as pills. Click a box or a host to pick it. */
export async function copy(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true } catch { return false }
}

export function curlFor(id: string, token = '<token>', params?: Record<string, unknown>) {
  const base = window.location.origin
  // a ' in a value would end the shell's quoting: close it, add an escaped ', open it again
  const json = JSON.stringify({ params }).replaceAll("'", "'\\''")
  const body = params && Object.keys(params).length ? ` \\\n  -H 'Content-Type: application/json' -d '${json}'` : ''
  return `curl -X POST -H 'X-Proxer-Token: ${token}' ${base}/api/hooks/jobs/${id}${body}`
}


// --- staged update ---------------------------------------------------------------------------------
export type StagedHost = {
  vm: string; role: 'pilot' | 'group'
  /** pending: its turn has not come; untouched: the run stopped before it */
  status: 'pending' | 'running' | 'healthy' | 'failed' | 'untouched'
  problems: string[]; rebootDue: boolean
}
export type StagedState = {
  status: 'running' | 'succeeded' | 'paused' | 'failed' | 'cancelled'
  pilot: string; hosts: StagedHost[]; failed?: string; untouched: string[]; reason?: string; timeout?: number
}
const names = (v: unknown) => (Array.isArray(v) ? v.map(String) : [])

/** The staged updates of a run (`rollout` and `rollout_host` events), one per upgrade with a pilot, in order. */
export function stagedUpdates(events: JobEvent[]): StagedState[] {
  const out: StagedState[] = []
  let open = false
  for (const e of events) {
    if (e.type === 'rollout') {
      const status = String(e.status) as StagedState['status']
      if (!open) {
        const pilot = String(e.pilot ?? '')
        // a run that never started (no pilot) lists the machines it left alone as its group
        const all = status === 'running' ? [pilot, ...names(e.group)] : names(e.group)
        out.push({ status, pilot, untouched: [], timeout: typeof e.health_timeout === 'number' ? e.health_timeout : undefined,
          hosts: all.map((vm) => ({ vm, role: vm === pilot ? 'pilot' : 'group', status: 'pending', problems: [], rebootDue: false })) })
      }
      const cur = out[out.length - 1]
      cur.status = status
      cur.untouched = names(e.untouched)
      if (typeof e.failed === 'string') cur.failed = e.failed
      if (typeof e.reason === 'string') cur.reason = e.reason
      open = status === 'running'
    } else if (e.type === 'rollout_host' && out.length) {
      const h = out[out.length - 1].hosts.find((x) => x.vm === e.vm)
      if (!h) continue
      h.status = String(e.status) as StagedHost['status']
      h.problems = names(e.problems)
      h.rebootDue = e.reboot_due === true
    }
  }
  return out
}

/** Where a difference of the drift check is, in the words of the other pages. */
export const DRIFT_LEVEL: Record<Drift['items'][number]['level'], string> = { infra: 'Proxmox', guest: 'software' }
