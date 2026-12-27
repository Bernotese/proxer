import { useEffect, useState } from 'react'
import { ask } from '../components/Confirm'
import { api } from '../api'
import { fmtBytes } from '../components/LiveStatus'
import { Card, ErrorBox, Field, Led } from '../components/ui'
import { jobEnd } from '../followJob'
import { useRole } from '../me'
import type { NasShareOffers, OwnBackup } from '../types'
import { ago, when } from './jobUtils'

/** The backups of Proxer itself: the archives in its container, and their copies on the NAS. */
export default function OwnBackupCard({ refresh = 0 }: { refresh?: number }) {
  const { canWrite, admin } = useRole()
  const [data, setData] = useState<OwnBackup | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [form, setForm] = useState(false)
  const load = () => api.ownBackup().then((d) => { setData(d); setError(null) }).catch((e) => setError((e as Error).message))
  useEffect(() => { void load() }, [refresh])

  const run = async () => {
    setBusy('Backing up…'); setError(null)
    try { setData(await api.runOwnBackup()) } catch (e) { setError((e as Error).message); await load() } finally { setBusy(null) }
  }
  const setUp = async (body: { nas?: string; dataset?: string; nfs?: string; keep: number }) => {
    setBusy('Saving…'); setError(null)
    try {
      const { apply } = await api.setOwnBackupTarget(body)
      setForm(false)
      if (apply) {
        setBusy('Creating the share on the NAS…')
        await jobEnd((await api.startJob('nas-apply', apply, { delete: false })).id)
      }
    } catch (e) { setError((e as Error).message); setBusy(null); await load(); return }
    await run()
  }
  const stop = async () => {
    if (!await ask('Stop copying the backups to the NAS? The copies that are there stay.', { action: 'Stop copying' })) return
    setBusy('Saving…'); setError(null)
    try {
      const s = await api.settings()
      await api.saveSettings({ ...s, own_backup: { nfs: '', keep: s.own_backup?.keep ?? 30 } })
    } catch (e) { setError((e as Error).message) } finally { await load(); setBusy(null) }
  }
  if (!data) return error ? <ErrorBox error={error} /> : null
  const { local, target, last } = data
  return (
    <Card title="Proxer itself" actions={canWrite && !form && <button className="small" disabled={!!busy} onClick={run}>{busy ?? 'Back up now'}</button>}>
      <div className="stack tight">
        <ErrorBox error={error} />
        <p className="muted small">Settings, history and secrets of Proxer, not your machines. Backed up every night into its own container.</p>
        <ul className="nas-alerts">
          <li><Led tone={local.newest ? 'ok' : 'warn'} label={local.newest ? 'ok' : 'none yet'} />
            <span>In the container: {local.newest ? <>{local.count} {local.count === 1 ? 'backup' : 'backups'}, the newest <span title={when(local.newest.time)}>{ago(local.newest.time)}</span>, {fmtBytes(local.newest.size)}</> : 'none yet'}
              {!data.encrypted && <div className="warn-text small">Not encrypted. Run <code>proxer backup --set-passphrase</code> in the container and keep the passphrase somewhere else.</div>}</span></li>
          <li><Led tone={!target.nfs ? 'off' : !last || (last.ok && last.error) ? 'warn' : last.ok ? 'ok' : 'bad'} label={!target.nfs ? 'off' : !last ? 'no copy yet' : last.ok ? 'ok' : 'failed'} />
            <span className="grow">On the NAS: {!target.nfs ? <span className="muted">no copy. If the disk of the container is lost, so are these backups.</span> : <>
              <span className="mono small">{target.nfs}</span>
              <div className={last && !last.ok ? 'bad-text small' : 'muted small'}>{!last ? 'No copy yet.' : last.ok ? <>{last.copies === null ? 'Copied' : <>{last.copies} {last.copies === 1 ? 'copy' : 'copies'}, the newest</>} <span title={when(last.checked)}>{ago(last.checked)}</span>{target.keep ? `; the newest ${target.keep} stay` : '; all of them stay'}{last.error && <span className="warn-text"> ({last.error})</span>}</> : <>{ago(last.checked)}: {last.error}</>}</div></>}</span>
            {admin && !form && (target.nfs
              ? <span className="row gap"><button className="small" disabled={!!busy} onClick={() => setForm(true)}>Change…</button><button className="small" disabled={!!busy} onClick={stop}>Stop</button></span>
              : <button className="small primary" disabled={!!busy || !data.encrypted} title={data.encrypted ? undefined : 'Only encrypted backups leave the container: set a passphrase first (see above)'} onClick={() => setForm(true)}>Copy to the NAS…</button>)}</li>
          <li><Led tone="none" /><span className="muted small">The workspace alone (the spec, without secrets and runs) can also go to a private git repository with every commit: <a href="#/settings/git">Settings › Git remote</a>.</span></li>
        </ul>
        {form && <TargetForm keep={target.keep} nfs={target.nfs} managed={data.managed} busy={busy} onCancel={() => setForm(false)} onSave={setUp} />}
      </div>
    </Card>
  )
}

function TargetForm({ keep: keepNow, nfs: nfsNow, managed, busy, onCancel, onSave }: { keep: number; nfs: string; managed?: OwnBackup['managed']; busy: string | null; onCancel: () => void; onSave: (b: { nas?: string; dataset?: string; nfs?: string; keep: number }) => void }) {
  const [nas, setNas] = useState<NasShareOffers['nas'] | null>(null)
  const [where, setWhere] = useState<'nas' | 'nfs'>(nfsNow && !managed ? 'nfs' : 'nas')
  const [conn, setConn] = useState(managed?.nas ?? '')
  const [dataset, setDataset] = useState(managed?.dataset ?? '')
  const [nfs, setNfs] = useState(managed ? '' : nfsNow)
  const [keep, setKeep] = useState(keepNow)
  const pick = (id: string, list = nas) => { setConn(id); setDataset(`${list?.find((n) => n.id === id)?.pools[0] ?? 'tank'}/proxer`) }
  useEffect(() => {
    api.nasShares().then((r) => { setNas(r.nas); if (managed) return; if (r.nas.length) pick(r.nas[0].id, r.nas); else setWhere('nfs') }).catch(() => { setNas([]); setWhere('nfs') })
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the form opens
  }, [])
  if (!nas) return <p className="muted small" role="status">Reading the NAS…</p>
  const ready = where === 'nas' ? !!conn && /^[^/\s]+\/\S+$/.test(dataset) : /^\S+:\/\S+$/.test(nfs)
  return (
    <form className="form" onSubmit={(e) => { e.preventDefault(); if (ready && !busy) onSave(where === 'nas' ? { nas: conn, dataset, keep } : { nfs, keep }) }}>
      <fieldset className="hub-choice plain">
        <legend>Where the copies go</legend>
        <label className="check"><input type="radio" name="own-where" checked={where === 'nas'} disabled={!nas.length} onChange={() => setWhere('nas')} /> <span>On TrueNAS: Proxer creates the dataset and a share only it may use{!nas.length && <> (<a href="#/integrations/new/truenas">connect TrueNAS</a> first)</>}</span></label>
        <label className="check"><input type="radio" name="own-where" checked={where === 'nfs'} onChange={() => setWhere('nfs')} /> An NFS share that is there already</label>
      </fieldset>
      <div className="row gap wrap">
        {where === 'nas' ? <>
          {nas.length > 1 && <Field label="NAS"><select value={conn} onChange={(e) => pick(e.target.value)}>{nas.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}</select></Field>}
          <Field label="Dataset" hint="Pool and name"><input className="mono" value={dataset} placeholder="tank/proxer" onChange={(e) => setDataset(e.target.value.trim())} /></Field>
        </> : <Field label="NFS share" hint="Proxer has to be able to write to it as root (no root squash)."><input className="mono" value={nfs} placeholder="nas.lab:/mnt/tank/proxer" onChange={(e) => setNfs(e.target.value.trim())} /></Field>}
        <Field label="Copies to keep" hint="0 = all. Older ones are removed."><input className="num" type="number" min={0} max={10000} value={keep} onChange={(e) => setKeep(Math.max(0, Math.floor(Number(e.target.value) || 0)))} /></Field>
      </div>
      <div className="row gap">
        <button className="primary" disabled={!ready || !!busy}>{busy ?? 'Save and copy now'}</button>
        <button type="button" disabled={!!busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}
