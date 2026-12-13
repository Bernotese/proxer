import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox } from '../components/ui'
import type { Schedule, ScheduleAction, ScheduleRow } from '../types'

const ACTIONS: ScheduleAction[] = ['drift', 'configure', 'apply', 'updates', 'upgrade', 'image-build', 'backup']
const when = (t?: number | null) => (t ? new Date(t * 1000).toLocaleString() : '—')

export default function Schedules() {
  const [rows, setRows] = useState<ScheduleRow[]>([])
  const [mine, setMine] = useState<Schedule[]>([])
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  const apply = (r: ScheduleRow[]) => {
    setRows(r)
    setMine(r.filter((x) => !x.builtin).map(({ id, cron, action, target, enabled, options }) => ({ id, cron, action, target, enabled, options })))
  }
  useEffect(() => { api.schedules().then(apply).catch((e) => setError(e.message)) }, [])

  const set = (i: number, patch: Partial<Schedule>) => { setSaved(false); setMine((m) => m.map((s, j) => (j === i ? { ...s, ...patch } : s))) }
  const save = async () => {
    setError(null)
    try { apply(await api.saveSchedules(mine.map((s) => ({ ...s, target: s.target || null })))); setSaved(true) } catch (e) { setError((e as Error).message) }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Schedules</h1>
          <p className="muted">Cron schedules in <code>schedules.yaml</code>. Image rebuilds come from each image's schedule, the drift check from Settings.</p>
        </div>
        <button className="primary" onClick={save}>{saved ? 'Saved ✓' : 'Save & commit'}</button>
      </header>
      <ErrorBox error={error} />
      <div className="stack">
        <Card title="Overview">
          <table className="table">
            <thead><tr><th>ID</th><th>Action</th><th>Target</th><th>Cron</th><th>Next run</th><th>Last run</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td><code>{r.id}</code> {r.builtin && <Badge>auto</Badge>} {!r.enabled && <Badge>off</Badge>}</td>
                  <td>{r.action}</td><td>{r.target ?? 'all'}</td><td><code>{r.cron}</code>{r.error && <div className="bad-text small">{r.error}</div>}</td>
                  <td className="small">{when(r.next)}</td>
                  <td className="small">
                    {r.last ? <>
                      <span className={`status-${r.last.status}`}>{r.last.status}</span> {when(r.last.at)}
                      {r.last.job && <> · <a href={`#/jobs/${r.last.job}`}>run</a></>}
                    </> : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
        <Card title="Your schedules" actions={<button onClick={() => setMine((m) => [...m, { id: `schedule-${m.length + 1}`, cron: '0 3 * * *', action: 'drift', target: null, enabled: true }])}>+ Add</button>}>
          {mine.length === 0 && <p className="muted">None yet. Examples: nightly <code>configure</code> of all machines, daily <code>updates</code> check, weekly <code>upgrade</code> (apt and compose stacks), weekly <code>backup</code>.</p>}
          {mine.length > 0 && (
            <table className="table">
              <thead><tr><th>ID</th><th>Action</th><th>Target</th><th>Cron</th><th>On</th><th /></tr></thead>
              <tbody>
                {mine.map((s, i) => (
                  <tr key={i}>
                    <td><input value={s.id} onChange={(e) => set(i, { id: e.target.value })} /></td>
                    <td><select value={s.action} onChange={(e) => set(i, { action: e.target.value as ScheduleAction })}>{ACTIONS.map((a) => <option key={a}>{a}</option>)}</select></td>
                    <td>
                      <input value={s.target ?? ''} placeholder={s.action === 'image-build' ? 'image id' : 'all'} onChange={(e) => set(i, { target: e.target.value })} />
                      {s.action === 'upgrade' && (
                        <label className="check small" style={{ marginTop: 4 }}>
                          <input type="checkbox" checked={!!s.options?.reboot} onChange={(e) => set(i, { options: { ...s.options, reboot: e.target.checked } })} /> reboot if required
                        </label>
                      )}
                    </td>
                    <td><input className="mono" value={s.cron} onChange={(e) => set(i, { cron: e.target.value })} /></td>
                    <td><input type="checkbox" checked={s.enabled} onChange={(e) => set(i, { enabled: e.target.checked })} /></td>
                    <td><button onClick={() => { setSaved(false); setMine((m) => m.filter((_, j) => j !== i)) }}>Remove</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="muted small">Cron: minute hour day month weekday, or @hourly, @daily, @weekly, @monthly.</p>
        </Card>
      </div>
    </>
  )
}
