import { useCallback, useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Meter, fmtBytes } from '../components/LiveStatus'
import { Card, ErrorBox, Led } from '../components/ui'
import { IconTile } from '../components/looks'
import { useRole } from '../me'
import type { NodesInfo, ProxmoxStorage, SpaceReport } from '../types'
import ConnectionPage from './ConnectionPage'
import { connOf, useConnections } from './connections'
import { ago, describeCron } from './jobUtils'
import NasSection, { NasOverviewPanel } from './IntegrationNas'

/** The storage machines use: the storages of Proxmox with their space, and every NAS with its state, datasets and shares. */
export default function Storage({ only }: { only?: string }) {
  const { canWrite } = useRole()
  const data = useConnections('nas')
  return (
    <ConnectionPage title="Storage" path="storage" only={only} data={data} kind="nas"
      intro="Where the disks of your machines are, and the datasets and shares on your NAS. A change on the NAS is saved first and reaches it with the next apply."
      empty={{ title: 'No NAS connected', text: 'Connect TrueNAS, and Proxer shows its state here and manages the datasets, volumes and shares your machines use.' }}
      help={{ check: 'Compare the datasets and shares on the NAS with what Proxer wants. Changes nothing.', apply: 'Create and update the datasets, volumes and shares; remove Proxer’s own shares that are no longer wanted (their files stay). Conflicts are left alone, data is never deleted.' }}
      before={only ? undefined : <><ProxmoxStorages /><MachineDisks /></>}>
      {(d) => <div className="stack"><NasOverviewPanel id={d.id} said={d.status?.message} /><NasSection conn={connOf(d)} said={d.status?.message} canWrite={canWrite} onSaved={data.replace} /></div>}
    </ConnectionPage>
  )
}

const HOLDS: Record<string, string> = {
  images: 'VM disks', rootdir: 'container volumes', backup: 'backups', iso: 'ISO images', vztmpl: 'container templates', import: 'disk images to import', snippets: 'snippets',
}
const holds = (content?: string) => (content ?? '').split(',').filter(Boolean).map((c) => HOLDS[c] ?? c).join(', ')

/** The storages of the default node. How full they are decides whether another machine fits. */
function ProxmoxStorages() {
  const [info, setInfo] = useState(() => seen<NodesInfo>('/api/nodes'))
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.nodes().then(setInfo).catch((e) => setError((e as Error).message)) }, [])
  const problem = error ?? (info && !info.ok ? info.error ?? 'no answer' : null)
  const list = [...(info?.storages ?? [])].sort((a, b) => a.storage.localeCompare(b.storage))
  const node = list.find((s) => s.node)?.node
  return (
    <Card title={node ? `Proxmox storages on ${node}` : 'Proxmox storages'} className="store-card">
      {problem ? <p className="status-line warn-text"><Led tone="warn" />Proxmox unavailable: {problem}</p>
        : !info ? <p className="muted" role="status">Reading Proxmox…</p>
          : list.length === 0 ? <p className="muted">Proxmox shows Proxer no storage.</p>
            : <ul className="store-list">{list.map((s) => <StorageRow key={s.storage} s={s} />)}</ul>}
    </Card>
  )
}

function StorageRow({ s }: { s: ProxmoxStorage }) {
  const away = !!s.status && s.status !== 'available'
  const pct = s.maxdisk ? Math.round(((s.disk ?? 0) / s.maxdisk) * 100) : null
  return (
    <li>
      <Led tone={away ? 'bad' : 'ok'} label={away ? 'not reachable' : 'reachable'} />
      <IconTile look={[/images|rootdir/.test(s.content ?? '') ? 'disc' : 'folder', 'coral']} size={14} /><div className="store-name"><strong>{s.storage}</strong>{s.plugintype && <span className="muted small"> {s.plugintype}{s.shared ? ', shared' : ''}</span>}<div className="muted small">{holds(s.content) || 'holds nothing'}</div></div>
      {away ? <span className="bad-text small">not reachable</span>
        : pct == null ? <span className="muted small">size unknown</span>
          : <Meter label={`${fmtBytes(s.maxdisk! - (s.disk ?? 0))} free`} value={pct} text={`${fmtBytes(s.disk ?? 0)} of ${fmtBytes(s.maxdisk!)}`} title={`${s.storage}: ${pct}% used`} />}
    </li>
  )
}

const WATCH_JOB = 'disk-space'
const SHOWN = 8 // disks before "Show all"; full ones are always shown

/** The disks inside the machines, as the last space check read them, and the job that warns when one runs full. */
export function MachineDisks() {
  const { canWrite } = useRole()
  const [report, setReport] = useState(() => seen<SpaceReport>('/api/space'))
  const [error, setError] = useState<string | null>(null)
  const [all, setAll] = useState(false)
  const [busy, setBusy] = useState<'ask' | 'watch' | null>(null)
  const load = useCallback(() => api.space().then(setReport), [])
  useEffect(() => { load().catch((e) => setError((e as Error).message)) }, [load])
  const during = async (what: 'ask' | 'watch', work: () => Promise<unknown>) => {
    setBusy(what); setError(null)
    try { await work() } catch (e) { setError((e as Error).message) }
    try { await load() } catch (e) { setError((e as Error).message) }
    setBusy(null)
  }
  const ask = () => during('ask', async () => {
    let job = await api.startJob('space-check')
    while (job.status === 'queued' || job.status === 'running') {
      await new Promise((r) => setTimeout(r, 1000))
      job = await api.job(job.id)
    }
    if (job.never_started && job.status === 'failed') throw new Error(`The check did not run: Proxer was restarted while it waited. [run ${job.id}]`)
    // a full disk or a machine that does not answer fails the run too, but the list says so itself
    const found = job.status === 'failed' ? await api.space() : null
    if (job.status === 'cancelled') throw new Error(`The check was cancelled. [run ${job.id}]`)
    if (found && ![...found.machines, ...(found.storages ? [found.storages] : [])].some((m) => m.error || m.disks.some((d) => d.low))) throw new Error(`The check failed. [run ${job.id}]`)
  })
  const watch = () => during('watch', () => api.saveJobDef({
    id: WATCH_JOB, name: 'Disk space', description: 'Warns when a machine or a storage of Proxmox runs out of space.', enabled: true,
    stages: [{ name: 'check', steps: [{ name: 'space', action: 'space-check', hosts: { all: true, names: [], tags: [], exclude: [] }, modules: null, target: null, options: { max_used: 85 }, continue_on_error: false }] }],
    triggers: { schedules: ['0 * * * *'], api: false }, notify: { discord: null, channels: [] }, params: {},
  }, true))
  if (!report) return error ? <Card title="Disks of the machines"><ErrorBox error={error} /></Card> : null
  const { machines, jobs } = report
  const watching = jobs.filter((j) => j.enabled && j.schedules.length > 0)
  const rows = [...machines].sort((a, b) => Math.max(0, ...b.disks.map((d) => d.percent)) - Math.max(0, ...a.disks.map((d) => d.percent)))
    .flatMap((m) => [...(m.error ? [{ m, d: null }] : []), ...m.disks.map((d) => ({ m, d }))])
    .sort((a, b) => Number(!b.d || b.d.low) - Number(!a.d || a.d.low))
  const shown = all ? rows : rows.slice(0, Math.max(SHOWN, rows.filter((r) => !r.d || r.d.low).length))
  return (
    <Card title="Disks of the machines" className="store-card" actions={<>
      {canWrite && <button disabled={!!busy} onClick={ask}>{busy === 'ask' ? 'Checking…' : 'Check now'}</button>}
    </>}>
      <ErrorBox error={error} />
      {watching.length > 0
        ? <p className="muted small">Watched by {watching.map((j, i) => <span key={j.id}>{i > 0 && ', '}<a href={`#/jobs/def/${j.id}`}>{j.name}</a> ({j.schedules.map(describeCron).join(', ')})</span>)}. Who hears of it is set under <a href="#/settings">Settings › Notifications</a>.</p>
        : jobs.length > 0
          ? <p className="muted small">The job <a href={`#/jobs/def/${jobs[0].id}`}>{jobs[0].name}</a> checks this, but it has no schedule or is switched off.</p>
          : canWrite && (
            <div className="row gap center between wrap">
              <p className="muted small">Nobody is warned yet when a disk runs full. This creates the job <code>{WATCH_JOB}</code>, which checks every machine and storage each hour and warns from 85%.</p>
              <button className="primary" disabled={!!busy} onClick={watch}>{busy === 'watch' ? 'Creating…' : 'Warn me'}</button>
            </div>
          )}
      {rows.length === 0 ? <p className="muted">Not checked yet.</p> : (
        <ul className="store-list">
          {shown.map(({ m, d }) => d ? (
            <li key={`${m.name}:${d.name}`}>
              <Led tone={d.low ? 'warn' : 'ok'} label={d.low ? 'almost full' : 'enough space'} />
              <IconTile look={['disc', 'coral']} size={14} />
              <div className="store-name"><strong>{m.name}</strong> <span className="mono small">{d.name}</span><div className="muted small">{d.type}{m.read ? `, read ${ago(m.read)}` : ''}</div></div>
              <Meter label={`${fmtBytes(d.free)} free`} value={d.percent} text={`${fmtBytes(d.used)} of ${fmtBytes(d.size)}`} title={`${m.name} ${d.name}: ${d.percent}% used, limit ${d.limit}%`} />
            </li>
          ) : (
            <li key={m.name}><Led tone="warn" label="not read" /><IconTile look={['server', 'blue']} size={14} /><div className="store-name"><strong>{m.name}</strong></div><span className="warn-text small">{m.error}</span></li>
          ))}
        </ul>
      )}
      {shown.length < rows.length && <button className="small" onClick={() => setAll(true)}>Show all {rows.length}</button>}
    </Card>
  )
}
