import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { jobEnd } from '../followJob'
import { useRole } from '../me'
import type { NasShareOffer, NasShareOffers } from '../types'
import { Badge, ErrorBox, Field, Led } from './ui'

const mountPoint = (path: string) => `/mnt/${(path.split('/').pop() ?? '').replace(/[^A-Za-z0-9._-]/g, '-') || 'nas'}`
/** The mount points and sources that stand in the text already. */
const linesOf = (text: string) => text.split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#')).map((l) => l.split(/\s+/))
const PATH = /^\/mnt\/[^/\s]+(\/[^/\s]+)+$/

/**
 * The NFS shares of the connected NAS as choices for the module `nfs`: one press writes the line. A share that is
 * not open to this machine can be opened to it, and a new one made, without leaving the page: both are saved in the
 * connection and put on the NAS by a run. Shows nothing without a NAS or for an account that may not see it.
 */
export default function NfsShares({ text, machine, onAdd }: { text: string; machine?: string; onAdd: (line: string) => void }) {
  const { canWrite, limited } = useRole()
  const [data, setData] = useState<NasShareOffers | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [form, setForm] = useState<{ nas: string; path: string } | null>(null)
  const load = useCallback(() => (limited ? Promise.resolve() : api.nasShares(machine || undefined).then(setData).catch(() => {})), [machine, limited])
  useEffect(() => { void load() }, [load])

  const lines = linesOf(text)
  const add = (s: Pick<NasShareOffer, 'source' | 'path'>) => {
    let at = mountPoint(s.path)
    for (let i = 2; lines.some((l) => l[1] === at); i++) at = `${mountPoint(s.path)}-${i}`
    onAdd(`${s.source} ${at}`)
  }
  // opening a share takes a few seconds: what was typed meanwhile must not be lost, so the newest `add` writes the line
  const latest = useRef(add)
  useEffect(() => { latest.current = add })
  if (!data?.nas.length) return null
  if (data.problem) return <p className="warn-text small">{data.problem[0].toUpperCase() + data.problem.slice(1)}.</p>
  /** Lets the machine in, applies it on the NAS and adds the line once the NAS says so: a run can succeed and leave a
      conflict alone. Shares that nothing wants any more stay (delete: false). */
  const share = async (nas: string, path: string) => {
    setBusy(path); setError(null)
    try {
      await api.shareWithMachines(nas, path, [machine!])
      await jobEnd((await api.startJob('nas-apply', nas, { delete: false })).id)
      const now = await api.nasShares(machine)
      setData(now)
      const made = now.shares.find((s) => s.connection === nas && s.path === path)
      if (made?.open !== 'yes') throw new Error(`The run is done, but ${path} is not open to ${machine} on the NAS. The page Storage says why.`)
      latest.current(made)
      return true
    } catch (e) { setError((e as Error).message); await load(); return false } finally { setBusy(null) }
  }
  const create = async () => {
    if (await share(form!.nas, form!.path.trim().replace(/\/+$/, ''))) setForm(null)
  }
  const spaces = (s: NasShareOffer) => /\s/.test(s.path)
  const start = () => { const n = data.nas[0]; setForm({ nas: n.id, path: `/mnt/${n.pools[0] ?? 'tank'}/` }) }
  return (
    <div className="nfs-shares">
      <div className="row between center"><strong>Shares on your NAS</strong>
        {canWrite && machine && !form && <button type="button" className="small" disabled={!!busy} onClick={start}>New share…</button>}</div>
      <ErrorBox error={error} />
      {data.nas.filter((n) => n.error).map((n) => <p key={n.id} className="warn-text small">{n.name} does not answer, its shares are those of the last check: {n.error}</p>)}
      {data.shares.length === 0 && <p className="muted small">No NFS share yet.</p>}
      <ul className="nas-alerts">
        {data.shares.map((s) => {
          const used = lines.some((l) => l[0]?.replace(/\/+$/, '') === s.source)
          const closed = s.open === 'no' || s.open === 'pending'
          return (
            <li key={`${s.connection}${s.path}`}>
              <Led tone={s.state === 'shared' && !closed ? 'ok' : 'warn'} label={s.state} />
              <span className="grow"><span className="mono small">{s.path}</span> <span className="muted small">on {s.nas}{s.comment && `, ${s.comment}`}</span>{s.readonly && <> <Badge>read only</Badge></>}
                {s.state === 'disabled' ? <div className="muted small">Switched off on the NAS.</div>
                  : spaces(s) ? <div className="muted small">A path with spaces cannot be mounted by this module.</div>
                    : s.open === 'pending' ? <div className="warn-text small">Open to {machine} after the next apply on the NAS.</div>
                      : s.open === 'unknown' ? <div className="muted small">Whether {machine} may mount it is not known: it is not saved or has no address yet.</div>
                        : s.open === 'no' ? <div className="warn-text small">Not open to {machine}.{!s.managed && <> Proxer does not manage this share: <a href={`#/storage/${encodeURIComponent(s.connection)}`}>take it over</a> or open it on the NAS.</>}</div>
                          : s.state === 'planned' && <div className="warn-text small">Not on the NAS yet: apply it on the page Storage.</div>}
              </span>
              {used ? <span className="muted small">in the list</span>
                : s.state === 'disabled' || spaces(s) ? null
                  : canWrite && machine && s.managed && closed
                    ? <button type="button" className="small" disabled={!!busy} title="Adds the machine to the share and applies it on the NAS now" onClick={() => share(s.connection, s.path)}>{busy === s.path ? 'Opening…' : `Open to ${machine} and add`}</button>
                    : <button type="button" className="small" disabled={!!busy} aria-label={`Add ${s.path}`} onClick={() => add(s)}>Add</button>}
            </li>
          )
        })}
      </ul>
      {form && (
        <div className="stack tight">
          <div className="row gap wrap">
            {data.nas.length > 1 && <Field label="NAS"><select value={form.nas} onChange={(e) => setForm({ nas: e.target.value, path: `/mnt/${data.nas.find((n) => n.id === e.target.value)?.pools[0] ?? 'tank'}/` })}>{data.nas.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}</select></Field>}
            <Field label="Folder on the NAS" hint={`/mnt/pool/name. The dataset is created when there is none. Only ${machine} may mount it, with the rights of root.`}><input className="mono" value={form.path} onChange={(e) => setForm({ ...form, path: e.target.value })} /></Field>
          </div>
          <div className="row gap center">
            <button type="button" disabled={!!busy || !PATH.test(form.path.trim().replace(/\/+$/, ''))} onClick={create}>{busy ? 'Creating…' : 'Create on the NAS and add'}</button>
            <button type="button" disabled={!!busy} onClick={() => setForm(null)}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  )
}
