import type { HostScope, Job, JobDef, JobEvent, PipelineState, PipelineStep } from '../types'

// --- status helpers --------------------------------------------------------------------------------
/** Run, stage, step and host states in the status language of docs/ui-design.md (lamp + word). */
export type RunTone = 'ok' | 'bad' | 'busy' | 'warn' | 'off' | 'none'
export const tone = (s?: string): RunTone =>
  s === 'succeeded' ? 'ok' : s === 'failed' ? 'bad' : s === 'running' || s === 'queued' ? 'busy'
    : s === 'skipped' ? 'warn' : s === 'cancelled' ? 'off' : 'none'
const ICONS: Record<string, string> = {
  succeeded: '✔', failed: '✘', running: '●', queued: '○', pending: '○', skipped: '–', cancelled: '■',
}
export const statusIcon = (s?: string) => ICONS[s ?? ''] ?? '○'
export const when = (t?: number | null) => (t ? new Date(t * 1000).toLocaleString() : '—')
export const ago = (t?: number | null) => {
  if (!t) return '—'
  const s = Math.max(0, Date.now() / 1000 - t)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}
export const duration = (a?: number | null, b?: number | null) => {
  if (!a) return '—'
  const s = Math.max(0, Math.round((b ?? Date.now() / 1000) - a))
  return s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`
}
export const runTitle = (j: Job) =>
  j.action === 'pipeline' ? (j.job_def ?? j.target ?? 'pipeline') : `${j.action}${j.target ? ` ${j.target}` : ''}`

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

const SCOPED = new Set(['configure', 'check', 'updates', 'upgrade', 'power', 'apply', 'deploy'])
export function stepDetail(s: PipelineStep): string {
  const bits: string[] = []
  if (SCOPED.has(s.action)) bits.push(scopeText(s.hosts))
  if (s.action === 'image-build') bits.push(s.target || 'every image')
  if (s.action === 'certificate') bits.push(s.target || 'every certificate that is due')
  if (s.modules) bits.push(s.modules.length ? `modules: ${s.modules.map((m) => m.id).join(', ')}` : 'no modules')
  else if (['configure', 'check', 'deploy'].includes(s.action)) bits.push("each machine's own modules")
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
  const body = params && Object.keys(params).length ? ` \\\n  -H 'Content-Type: application/json' -d '${JSON.stringify({ params })}'` : ''
  return `curl -X POST -H 'X-Proxer-Token: ${token}' ${base}/api/hooks/jobs/${id}${body}`
}

