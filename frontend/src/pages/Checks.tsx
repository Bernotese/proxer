import { useCallback, useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { IconTile, type Look } from '../components/looks'
import { Card, ErrorBox, Led, PageSkeleton } from '../components/ui'
import { CheckViews } from '../components/Views'
import { useRole } from '../me'
import type { CheckRow, JobDef, JobDefAction, Settings } from '../types'
import { ago, describeCron, when } from './jobUtils'

const LOOK: Record<string, Look> = {
  drift: ['eye', 'purple'], updates: ['updates', 'teal'], services: ['activity', 'purple'], space: ['disc', 'purple'],
  certificates: ['shield', 'purple'], backups: ['disc', 'coral'], 'restore-tests': ['disc', 'coral'],
  proxer: ['updates', 'teal'],
}

const newJob = (id: string, name: string, description: string, action: JobDefAction, options: Record<string, unknown>, cron: string): JobDef => ({
  id, name, description, enabled: true,
  stages: [{ name: 'check', steps: [{ name, action, hosts: { all: true, names: [], tags: [], exclude: [] }, modules: null, target: null, options, continue_on_error: false }] }],
  triggers: { schedules: [cron], api: false }, notify: { channels: [] }, params: {},
})
/** The jobs "Switch on" creates. They can be changed afterwards like every other job. */
const STARTERS: Record<string, { says: string; job: () => JobDef }> = {
  space: { says: 'Every hour, from 85% full.', job: () => newJob('disk-space', 'Disk space', 'Warns when a machine or a storage of Proxmox runs out of space.', 'space-check', { max_used: 85 }, '0 * * * *') },
  'restore-tests': { says: 'Two machines every Sunday at 04:00, those that have waited longest.', job: () => newJob('restore-test', 'Restore test', 'Restores the newest backup of two machines as isolated copies, checks them and deletes them.', 'restore-test', { count: 2 }, '0 4 * * 0') },
}

const CHOICES = { minutes: [0, 5, 15, 30, 60, 180, 360, 720, 1440], hours: [0, 1, 6, 12, 24, 48, 168] }
export function everyText(n: number, unit: 'minutes' | 'hours'): string {
  if (n === 0) return 'off'
  const min = unit === 'hours' ? n * 60 : n
  if (min % 1440 === 0) return min === 1440 ? 'every day' : min === 10080 ? 'every week' : `every ${min / 1440} days`
  if (min % 60 === 0) return min === 60 ? 'every hour' : `every ${min / 60} hours`
  return min === 1 ? 'every minute' : `every ${min} minutes`
}

/** Every check that repeats, with the switch it has: a setting or a job. Saved where it always was. */
export default function Checks() {
  const { admin, canWrite } = useRole()
  const [rows, setRows] = useState(() => seen<{ checks: CheckRow[] }>('/api/checks')?.checks ?? null)
  const [error, setError] = useState<string | null>(null)  // of a change
  const [loading, setLoading] = useState<string | null>(null)  // of the list, gone with the next answer
  const [busy, setBusy] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const load = useCallback(() => api.checks().then((r) => { setRows(r.checks); setLoading(null) }), [])
  useEffect(() => {
    const get = () => { load().catch((e) => setLoading((e as Error).message)) }
    get()
    const t = window.setInterval(get, 15000)
    return () => window.clearInterval(t)
  }, [load])
  const change = async (c: CheckRow, work: () => Promise<unknown>) => {
    setBusy(c.id); setError(null); setSaid(null)
    try { await work(); await load(); setSaid(`${c.title}: saved`) } catch (e) { setError((e as Error).message); load().catch(() => {}) } finally { setBusy(null) }
  }
  if (!rows) return loading ? <ErrorBox error={loading} /> : <PageSkeleton title="Checks" />
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Checks</h1>
          <p className="muted">What Proxer looks at by itself. Who is told is under <a href="#/notifications">Notifications</a>. <DocsLink to="checks" /></p>
        </div>
        <CheckViews at="checks" />
      </header>
      <ErrorBox error={error ?? loading} />
      {said && <p className="status-line" role="status"><Led tone="ok" />{said}</p>}
      <Card>
        <table className="table fold">
          <thead><tr><th>Check</th><th>How often</th><th>Last result</th><th>Who is told</th></tr></thead>
          <tbody>
            {rows.map((c) => (
              <tr key={c.id}>
                <td className="fold-wide">
                  <span className="row gap center"><IconTile look={LOOK[c.id] ?? ['eye', 'purple']} size={14} /><a href={c.href}><strong>{c.title}</strong></a></span>
                  <div className="muted small">{c.text}</div>
                </td>
                <td className="fold-wide"><HowOften c={c} admin={admin} canWrite={canWrite} busy={busy !== null} change={(work) => change(c, work)} /></td>
                <td className="fold-mid small"><LastResult c={c} /></td>
                <td className="small"><span className="fold-word muted">told: </span>{c.channels.length > 0 ? c.channels.join(', ') : <span className={c.on ? 'warn-text' : 'muted'}>nobody</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  )
}

const same = (a: string[], b: string[]) => a.length === b.length && [...a].sort().join('\n') === [...b].sort().join('\n')

function HowOften({ c, admin, canWrite, busy, change }: { c: CheckRow; admin: boolean; canWrite: boolean; busy: boolean; change: (work: () => Promise<unknown>) => void }) {
  const s = c.setting
  const start = STARTERS[c.id]
  const [own, setOwn] = useState<string | null>(null)  // an interval that is not in the list, while it is typed
  const setEvery = (value: number) => change(async () => {
    const now = await api.settings()  // on top of what is stored: another page may have saved meanwhile
    return api.saveSettings({ ...now, [s!.key]: value } as Settings)
  })
  const setJob = (row: CheckRow['jobs'][number], enabled: boolean) => change(async () => {
    const { job } = await api.jobDef(row.id)
    // the job as this row shows it, or nothing: somebody may have changed or replaced it meanwhile
    const steps = new Set<string>(job.stages.flatMap((x) => x.steps.map((y) => y.action)))
    const also = [...steps].filter((a) => !c.actions.includes(a))
    if (job.enabled !== row.enabled || also.length === steps.size || !same(also, row.also) || !same(job.triggers.schedules, row.schedules))
      throw new Error(`The job ${row.name} was changed meanwhile. Nothing was saved: look at the row again.`)
    return api.saveJobDef({ ...job, enabled })
  })
  return (
    <div className="stack tight">
      {s && (admin
        ? own === null ? <select aria-label={`${c.title}: how often`} value={s.value} disabled={busy} onChange={(e) => e.target.value === 'own' ? setOwn(String(s.value || '')) : setEvery(Number(e.target.value))}>
          {[...new Set([...CHOICES[s.unit], s.value])].sort((a, b) => a - b).map((n) => <option key={n} value={n}>{everyText(n, s.unit)}</option>)}
          <option value="own">another interval…</option>
        </select>
          : <form className="row gap center" onSubmit={(e) => { e.preventDefault(); setOwn(null); setEvery(Number(own)) }}>
            <input type="number" className="narrow" aria-label={`${c.title}: every how many ${s.unit}`} min={1} max={s.max} step={1} required autoFocus value={own} onChange={(e) => setOwn(e.target.value)} />
            <span className="muted small">{s.unit}</span>
            <button type="submit" className="small" disabled={busy}>Save</button>
            <button type="button" className="small" onClick={() => setOwn(null)}>Cancel</button>
          </form>
        : <span>{everyText(s.value, s.unit)}</span>)}
      {c.automatic && <span>{c.on ? 'automatic, every night' : 'automatic, once there is a certificate'}</span>}
      {c.jobs.map((j) => (
        <div key={j.id} className="small">
          <label className="check"><input type="checkbox" aria-label={`Job ${j.name}`} checked={j.enabled} disabled={!canWrite || busy} onChange={(e) => setJob(j, e.target.checked)} /> <span>{j.schedules.length > 0 ? j.schedules.map(describeCron).join(', ') : 'without a schedule'}</span></label>
          <div className="muted">job <a href={`#/jobs/def/${encodeURIComponent(j.id)}`}>{j.name}</a>{j.also.length > 0 && `, which also does ${j.also.join(', ')}`}</div>
        </div>
      ))}
      {!s && !c.automatic && c.jobs.length === 0 && (start
        ? <>
          <span className="muted small">off. {start.says}</span>
          {canWrite && <div><button type="button" className="small" aria-label={`Switch on: ${c.title}`} disabled={busy} onClick={() => change(() => api.saveJobDef(start.job(), true))}>Switch on</button></div>}
        </>
        : <span className="muted small">off. <a href={c.href}>Set up {c.title.toLowerCase()}</a></span>)}
      {c.next && <span className="muted small">next {when(c.next)}</span>}
    </div>
  )
}

function LastResult({ c }: { c: CheckRow }) {
  if (!c.last && !c.result) return <span className="muted">{c.on ? 'nothing yet' : 'never ran'}</span>
  const failed = c.last?.status === 'failed'
  return (
    <>
      {c.result && <div className="status-line"><Led tone={c.result.state} />{c.result.text}</div>}
      {failed && (!c.result || c.result.state === 'ok') && <div className="status-line"><Led tone="bad" />the last run failed</div>}
      {!c.result && !failed && c.last?.status && <div>{c.last.status}</div>}
      {c.last && <div className="muted">{c.last.at ? ago(c.last.at) : ''}{c.last.run && <> · <a href={`#/jobs/${c.last.run}`}>run</a></>}</div>}
    </>
  )
}
