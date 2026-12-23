import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api } from '../api'
import { Icon } from '../components/icons'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { Meter, fmtBytes, fmtUptime } from '../components/LiveStatus'
import { Badge, Card, Empty, ErrorBox, Field, Led, ListInput, Modal, type Tone } from '../components/ui'
import { useDirtyGuard } from '../router'
import type {
  Integration, IntegrationDetail, MachineRef, NasConfig, NasCounts, NasDatasetSpec, NasDetail, NasItem, NasNfsSpec, NasOverview, NasPool,
  NasShareKind, NasSmbSpec, NasStatus,
} from '../types'
import { ago, when } from './jobUtils'

type RowStatus = NasStatus | 'unchecked'
/** What the diff calls a dataset or share, in the words and lamps of the UI. */
const STATUS: Record<RowStatus, { tone: Tone | 'none'; word: string; help: string }> = {
  conflict: { tone: 'bad', word: 'conflict', help: 'It exists on the NAS with other settings and is not Proxer’s. It is left alone until you take it over.' },
  error: { tone: 'bad', word: 'error', help: 'It cannot be done as wanted. It is left alone.' },
  create: { tone: 'warn', word: 'missing', help: 'Not on the NAS yet. An apply creates it.' },
  update: { tone: 'drift', word: 'different', help: 'The NAS has other settings. An apply changes them.' },
  delete: { tone: 'warn', word: 'to remove', help: 'Proxer’s share that nothing wants any more. An apply removes the share, its files stay.' },
  ok: { tone: 'ok', word: 'ok', help: 'On the NAS as wanted.' },
  unchecked: { tone: 'none', word: 'not checked', help: 'Changed or added since the last check. Run Check.' },
  foreign: { tone: 'off', word: 'foreign', help: 'Not managed by Proxer, which never touches it.' },
}
const ORDER: RowStatus[] = ['conflict', 'error', 'create', 'update', 'delete', 'unchecked', 'ok', 'foreign']
const PURPOSE = { default: 'General', multiprotocol: 'Together with an NFS share', timemachine: 'Time Machine backups' }

const show = (v: unknown) => (v == null || v === '' ? '—' : Array.isArray(v) ? v.join(', ') || 'everyone' : typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v))
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

export function NasSummary({ counts }: { counts: NasCounts | null }) {
  if (!counts) return <span className="muted small">no check yet</span>
  return (
    <span className="row gap wrap center">
      <Badge tone="ok">{counts.ok} ok</Badge>
      {counts.create > 0 && <Badge tone="warn">{counts.create} missing</Badge>}
      {counts.update > 0 && <Badge tone="drift">{counts.update} different</Badge>}
      {counts.conflict > 0 && <Badge tone="bad">{plural(counts.conflict, 'conflict')}</Badge>}
      {counts.error > 0 && <Badge tone="bad">{plural(counts.error, 'error')}</Badge>}
      {counts.delete > 0 && <Badge tone="warn">{counts.delete} to remove</Badge>}
    </span>
  )
}

// --- overview ---------------------------------------------------------------------------------------
const poolTone = (p: NasPool): Tone => (!p.healthy ? 'bad' : p.warning ? 'warn' : 'ok')
const alertTone = (level: string): Tone => (['critical', 'alert', 'emergency', 'error'].includes(level) ? 'bad' : level === 'warning' ? 'warn' : 'off')

function scanText(p: NasPool): string {
  const s = p.scan
  if (!s) return 'never scrubbed'
  const errors = s.errors ? `, ${plural(s.errors, 'error')}` : ''
  if (s.state === 'scanning') return `${s.kind} running, ${Math.round(s.percentage ?? 0)}%${errors}`
  return `last ${s.kind} ${s.state}${s.ended ? ` ${ago(s.ended)}` : ''}${errors}`
}

/** The NAS as it is now: health, capacity, disks, utilisation. Read when the page opens and on Refresh.
 *  `said`: what the page shows about the connection already. */
export function NasOverviewPanel({ id, said }: { id: string; said?: string }) {
  const [data, setData] = useState<NasOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const load = useCallback(() => {
    api.nasOverview(id).then((d) => { setData(d); setError(null) }).catch((e) => setError((e as Error).message)).finally(() => setLoading(false))
  }, [id])
  useEffect(load, [load])
  const refresh = () => { setLoading(true); load() }
  if (!data) return error ? <div className="stack">{error !== said && <ErrorBox error={error} />}<div className="row gap center wrap"><button disabled={loading} onClick={refresh}>{loading ? 'Reading…' : 'Try again'}</button><span className="muted">The NAS cannot be read right now.</span></div></div> : <p className="muted" role="status">Reading the NAS…</p>
  const { system: sys, pools, disks, alerts, load: use, update } = data
  const usedMem = sys?.memory && use?.memory_available != null ? sys.memory - use.memory_available : null
  const degrees = (disks ?? []).flatMap((d) => (d.temperature != null ? [d.temperature] : []))
  const [cool, hot] = [Math.min(...degrees), Math.max(...degrees)]
  const heat = degrees.length ? `, ${cool === hot ? '' : `${cool} to `}${hot} °C` : ''
  return (
    <div className="stack">
      <ErrorBox error={error} />
      <div className="row gap center wrap nas-facts">
        <strong>{sys?.hostname ?? 'NAS'}</strong>
        <span className="muted">{data.version}{sys?.uptime != null && ` · up ${fmtUptime(sys.uptime)}`}</span>
        {update?.available && <Badge tone="warn" title="Updates are installed in the TrueNAS web interface.">update {update.available}</Badge>}
        {update?.available && update.url && <a href={update.url} target="_blank" rel="noreferrer">Release notes</a>}
        <span className="muted small nas-read">read {new Date(data.read * 1000).toLocaleTimeString()}</span>
        <button className="small" disabled={loading} onClick={refresh}>{loading ? 'Reading…' : 'Refresh'}</button>
      </div>
      {data.notes.length > 0 && <div className="warn" role="status">Not everything could be read: {data.notes.join('; ')}</div>}
      {alerts && alerts.length > 0 && (
        <Card title={plural(alerts.length, 'alert')}>
          <ul className="nas-alerts">
            {alerts.map((a, i) => <li key={i}><Led tone={alertTone(a.level)} label={a.level} /><span>{a.text} <span className="muted small">{a.level}{a.since ? `, ${ago(a.since)}` : ''}</span></span></li>)}
          </ul>
        </Card>
      )}
      <div className="split">
        <Card title="Pools">
          {!pools ? <p className="muted">Not readable.</p> : pools.length === 0 ? <Empty title="No pool yet">Create one in the TrueNAS web interface: Proxer manages datasets and shares, not pools.</Empty> : pools.map((p) => {
            const total = p.used != null && p.available != null ? p.used + p.available : null
            const pct = total ? Math.round((p.used! / total) * 100) : 0
            return (
              <div key={p.name} className="dash-node">
                <div className="dash-node-head"><Led tone={poolTone(p)} /><strong>{p.name}</strong> {(p.status ?? 'unknown').toLowerCase()}<span className="muted small">{scanText(p)}</span></div>
                {total != null && <Meter label="Used" value={pct} text={`${fmtBytes(p.used!)} of ${fmtBytes(total)} (${pct}%)`} title={`${fmtBytes(p.available!)} free. What can be stored after parity; the disks together have ${fmtBytes(p.raw_size ?? 0)}.`} />}
                {p.detail && <p className="warn-text small nas-detail">{p.detail}</p>}
              </div>
            )
          })}
        </Card>
        <Card title="Utilisation" actions={use && <span className="muted small">mean of the last minute</span>}>
          {!use && !sys ? <p className="muted">Not readable.</p> : (
            <div className="stack tight">
              {use?.cpu != null && <Meter label="CPU" value={Math.min(100, Math.round(use.cpu))} text={`${Math.round(use.cpu)}%${sys?.cores ? ` of ${sys.cores} threads` : ''}`} />}
              {usedMem != null && sys?.memory && <Meter label="Memory" value={Math.round((usedMem / sys.memory) * 100)} text={`${fmtBytes(usedMem)} of ${fmtBytes(sys.memory)}`} title="Includes the ZFS cache (ARC), which gives memory back when something else needs it." />}
              <dl className="facts">
                {sys?.loadavg.length ? <><dt>Load</dt><dd>{sys.loadavg.map((l) => l.toFixed(2)).join(' · ')} <span className="muted small">(1, 5, 15 min)</span></dd></> : null}
                {sys?.cpu && <><dt>Processor</dt><dd>{sys.cpu}</dd></>}
                {sys?.model && <><dt>System</dt><dd>{sys.model}</dd></>}
              </dl>
            </div>
          )}
        </Card>
      </div>
      <details className="advanced">
        <summary>{disks ? plural(disks.length, 'disk') : 'Disks'}{heat}</summary>
        {!disks ? <p className="muted">Not readable.</p> : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Disk</th><th>Model</th><th>Size</th><th>Pool</th><th>Temperature</th><th>Read</th><th>Write</th></tr></thead>
              <tbody>
                {disks.map((d) => {
                  const io = use?.disks[d.name]
                  return (
                    <tr key={d.name}>
                      <td className="mono">{d.name}</td>
                      <td>{d.model || '—'}<div className="muted small">{[d.type, d.serial].filter(Boolean).join(' · ')}</div></td>
                      <td className="nowrap">{d.size ? fmtBytes(d.size) : '—'}</td>
                      <td>{d.pool ?? <span className="muted">unused</span>}</td>
                      <td>{d.temperature != null ? `${d.temperature} °C` : '—'}</td>
                      <td className="nowrap">{io ? `${fmtBytes(io.read)}/s` : '—'}</td>
                      <td className="nowrap">{io ? `${fmtBytes(io.write)}/s` : '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </details>
    </div>
  )
}

// --- datasets and shares ------------------------------------------------------------------------------
type Spec = NasDatasetSpec | NasNfsSpec | NasSmbSpec
type Row = { kind: NasShareKind; key: string; status: RowStatus; index: number; spec: Spec | null; item: NasItem | null; problem: string | null }
type Lists = { datasets: NasDatasetSpec[]; nfs: NasNfsSpec[]; smb: NasSmbSpec[] }
const FIELD: Record<NasShareKind, keyof Lists> = { dataset: 'datasets', nfs: 'nfs', smb: 'smb' }
const KIND: Record<NasShareKind, string> = { dataset: 'dataset', nfs: 'NFS share', smb: 'SMB share' }
const nameOf = (kind: NasShareKind, s: Spec) => (kind === 'nfs' ? (s as NasNfsSpec).path : (s as NasDatasetSpec | NasSmbSpec).name)
const same = (kind: NasShareKind, a: string, b: string) => (kind === 'smb' ? a.toLowerCase() === b.toLowerCase() : a === b)

const BLANK: { dataset: NasDatasetSpec; nfs: NasNfsSpec; smb: NasSmbSpec } = {
  dataset: { name: '', kind: 'filesystem', comment: '', compression: 'inherit', quota_gib: null, size_gib: null, sparse: true, preset: 'generic' },
  nfs: { path: '', comment: '', machines: [], clients: [], networks: [], everyone: false, readonly: false, access: 'squash', map_user: null, map_group: null, enabled: true },
  smb: { name: '', path: '', comment: '', readonly: false, browsable: true, purpose: 'default', enabled: true },
}

/** The wanted datasets, volumes and shares with the state of the last check, their editors, and taking over
 *  what the NAS holds already. Saved with the connection; check and apply are runs, started by the page.
 *  `said`: what the page shows about the connection already. */
export default function NasSection({ conn, said, canWrite, onSaved }: {
  conn: Integration; said?: string; canWrite: boolean; onSaved: (d: IntegrationDetail) => void
}) {
  const [detail, setDetail] = useState<NasDetail | null>(null)
  const [vms, setVms] = useState<MachineRef[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState<{ kind: NasShareKind; index: number; spec: Spec; exists: boolean } | null>(null)
  // entries saved here after the last check: its verdict on them is old
  const [touched, setTouched] = useState<Set<string>>(new Set())
  const lists = useMemo<Lists>(() => {
    const c = conn.config as Partial<NasConfig>
    return { datasets: c.datasets ?? [], nfs: c.nfs ?? [], smb: c.smb ?? [] }
  }, [conn])

  const load = useCallback(() => api.nas(conn.id).then(setDetail).catch((e) => setError((e as Error).message)), [conn.id])
  useEffect(() => { load() }, [load, conn.config])
  useEffect(() => { api.machines().then(setVms).catch(() => {}) }, [])

  const save = async (kind: NasShareKind, next: Spec[], key: string, dataset?: string) => {
    setBusy(true); setError(null)
    try {
      const more = dataset ? { datasets: [...lists.datasets, { ...BLANK.dataset, name: dataset }] } : {}
      onSaved(await api.saveIntegration({ ...conn, config: { ...conn.config, ...more, [FIELD[kind]]: next } }))
      setTouched((t) => new Set(t).add(`${kind}/${key.toLowerCase()}`))
      return null
    } catch (e) { return (e as Error).message } finally { setBusy(false) }
  }
  const remove = async (r: Row) => {
    const what = r.kind === 'dataset'
      ? 'It stays on the NAS with all its data: Proxer never deletes a dataset or volume.'
      : 'The next apply removes the share from the NAS if it is Proxer’s. Its files stay.'
    if (!r.spec || !window.confirm(`Stop managing ${r.key}? ${what}`)) return
    setError(await save(r.kind, (lists[FIELD[r.kind]] as Spec[]).filter((_, i) => i !== r.index), r.key))
  }
  const adopt = async (r: Row) => {
    const it = r.item
    if (!it) return
    const then = it.status === 'conflict'
      ? `Proxer may change it from then on: the next apply sets ${it.changes.map((c) => c.field).join(', ')}.`
      : 'It is written into this connection as it is now.'
    if (!window.confirm(`Manage ${it.key} with Proxer? ${then} Nothing changes on the NAS right now.`)) return
    setBusy(true); setError(null)
    try {
      setDetail(await api.adoptNasItem(conn.id, { kind: r.kind, key: it.key, id: it.id }))
      setTouched(new Set())
      onSaved(await api.integration(conn.id))
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  const rep = detail?.report ?? null
  const rows = (kind: NasShareKind): Row[] => {
    const items = (rep?.items ?? []).filter((i) => i.kind === kind)
    const out: Row[] = (lists[FIELD[kind]] as Spec[]).map((spec, index) => {
      const key = nameOf(kind, spec)
      const item = items.find((i) => !['delete', 'foreign'].includes(i.status) && same(kind, i.key, key)) ?? null
      const problem = kind === 'nfs' ? detail?.nfs.find((n) => n.path === key)?.error ?? null : null
      const old = touched.has(`${kind}/${key.toLowerCase()}`)
      return { kind, key, index, spec, item: old ? null : item, problem, status: problem ? 'error' : item && !old ? item.status : 'unchecked' }
    })
    for (const it of items) {
      if (['delete', 'foreign'].includes(it.status)) out.push({ kind, key: it.key, index: -1, spec: null, item: it, problem: null, status: it.status })
    }
    return out.sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || a.key.localeCompare(b.key))
  }
  const services = (rep?.items ?? []).filter((i) => i.kind === 'service' && i.status !== 'ok')
  // where a share can be: the filesystems on the NAS and the wanted ones
  const paths = [...new Set([
    ...(rep?.items ?? []).filter((i) => i.kind === 'dataset' && i.type === 'filesystem' && i.path).map((i) => i.path!),
    ...lists.datasets.filter((d) => d.kind === 'filesystem').map((d) => `/mnt/${d.name}`),
  ])].sort()

  const section = (kind: NasShareKind, title: string, empty: string, head: string[], cells: (r: Row) => ReactNode) => (
    <Section
      title={title} kind={kind} empty={empty} head={head} cells={cells} rows={rows(kind)} busy={busy} editable={canWrite}
      onAdd={() => setEditing({ kind, index: -1, spec: BLANK[kind], exists: false })}
      onEdit={(r) => setEditing({ kind, index: r.index, spec: r.spec!, exists: r.item?.status !== 'create' })}
      onRemove={remove} onAdopt={adopt}
    />
  )

  return (
    <div className="stack">
      <ErrorBox error={error} />
      {rep?.error && rep.error !== said && <div className="error" role="alert">The last {rep.mode} failed: {rep.error}</div>}
      <div className="row gap center wrap">
        {!(rep?.error && rep.items.length === 0) && <NasSummary counts={rep?.counts ?? null} />}
        {rep && <span className="muted small">last {rep.mode} {when(rep.checked)}</span>}
        {!rep && <span className="muted small">Check reads what the NAS holds and changes nothing.</span>}
      </div>
      {services.map((s) => (
        <p key={s.key} className="warn" role="status">The {s.key.toUpperCase()} service: {s.status === 'update' ? 'not running, or not started at boot. An apply starts it.' : s.note}</p>
      ))}
      {section('dataset', 'Datasets and volumes', 'A dataset is a folder tree with settings of its own, a volume a block device (zvol). Proxer never deletes either.',
        ['Name', 'Kind', 'Space'], (r) => {
          const d = r.spec as NasDatasetSpec | null
          const volume = (d?.kind ?? r.item?.type) === 'volume'
          const size = d ? (volume ? d.size_gib : d.quota_gib) : null
          const bytes = volume ? r.item?.size : r.item?.quota
          const limit = size ? `${size} GiB` : !d && bytes ? fmtBytes(bytes) : null
          return <>
            <td className="token"><span className="mono small">{r.key}</span><Comment text={d ? d.comment : r.item?.comment} />{r.item?.locked && <Badge tone="warn">locked</Badge>}</td>
            <td>{volume ? 'volume' : 'dataset'}</td>
            <td>{[r.item?.used != null && `${fmtBytes(r.item.used)} used`, limit ? (volume ? `${limit} in size` : `at most ${limit}`) : !volume && 'no quota'].filter(Boolean).join(', ')}</td>
          </>
        })}
      {section('nfs', 'NFS shares', 'For Linux machines and Proxmox. Say per share which machines or networks may mount it.',
        ['Path', 'Who may mount it', 'Access'], (r) => {
          const s = r.spec as NasNfsSpec | null
          const who = s ? [...s.machines, ...s.clients, ...s.networks] : r.item?.clients ?? []
          return <>
            <td className="token"><span className="mono small">{r.key}</span><Comment text={s ? s.comment : r.item?.comment} /></td>
            <td className="small">{who.length ? who.join(', ') : <span className="warn-text">everyone</span>}</td>
            <td className="small">{(s ? s.readonly : r.item?.readonly) ? 'read only' : 'read and write'}{(s ? s.enabled : r.item?.enabled) === false && <Badge tone="off">disabled</Badge>}</td>
          </>
        })}
      {section('smb', 'SMB shares', 'For Windows, macOS and file managers. The users who may open them are managed on the NAS.',
        ['Name', 'Path', 'Access'], (r) => {
          const s = r.spec as NasSmbSpec | null
          return <>
            <td><strong>{r.key}</strong><Comment text={s ? s.comment : r.item?.comment} /></td>
            <td className="mono small token">{s ? s.path : r.item?.path}</td>
            <td className="small">{(s ? s.readonly : r.item?.readonly) ? 'read only' : 'read and write'}{(s ? s.enabled : r.item?.enabled) === false && <Badge tone="off">disabled</Badge>}</td>
          </>
        })}
      {editing && (
        <Editor
          kind={editing.kind} spec={editing.spec} isNew={editing.index < 0} exists={editing.exists} vms={vms} paths={paths} known={!!rep && !rep.error}
          taken={(lists[FIELD[editing.kind]] as Spec[]).filter((_, i) => i !== editing.index).map((s) => nameOf(editing.kind, s))}
          onClose={() => setEditing(null)}
          onSave={async (spec, dataset) => {
            const list = lists[FIELD[editing.kind]] as Spec[]
            const problem = await save(editing.kind, editing.index < 0 ? [...list, spec] : list.map((s, i) => (i === editing.index ? spec : s)), nameOf(editing.kind, spec), dataset)
            if (!problem) setEditing(null)
            return problem
          }}
        />
      )}
    </div>
  )
}

const Comment = ({ text }: { text?: string | null }) => (text ? <div className="muted small">{text}</div> : null)

function Section({ title, kind, empty, head, rows, cells, editable, busy, onAdd, onEdit, onRemove, onAdopt }: {
  title: string; kind: NasShareKind; empty: string; head: string[]; rows: Row[]; cells: (r: Row) => ReactNode; editable: boolean; busy: boolean
  onAdd: () => void; onEdit: (r: Row) => void; onRemove: (r: Row) => void; onAdopt: (r: Row) => void
}) {
  const [showForeign, setShowForeign] = useState(false)
  const foreign = rows.filter((r) => r.status === 'foreign').length
  const shown = showForeign ? rows : rows.filter((r) => r.status !== 'foreign')
  const entries = (r: Row): MenuEntry[] => {
    const it = r.item
    const theirs = !!it && (['conflict', 'foreign'].includes(it.status) || (it.status === 'ok' && !it.owned))
    return [
      ...(theirs ? [{ label: 'Take over…', icon: 'lock', note: 'Manage it with Proxer. Nothing changes on the NAS right now.', disabled: busy, onPick: () => onAdopt(r) }] : []),
      ...(r.spec ? [{ label: 'Edit', icon: 'edit', disabled: busy, onPick: () => onEdit(r) }, { label: 'Remove…', icon: 'trash', note: kind === 'dataset' ? 'Only from this list: it stays on the NAS with its data.' : undefined, disabled: busy, onPick: () => onRemove(r) }] : []),
    ]
  }
  return (
    <Card title={title} actions={editable && <button className="small" disabled={busy} onClick={onAdd}><Icon name="plus" />{kind === 'dataset' ? 'New dataset or volume' : `New ${KIND[kind]}`}</button>}>
      <div className="stack tight">
        {shown.length === 0 ? <p className="muted">None managed by Proxer yet. {empty}</p> : (
          <div>
            <table className="table fold">
              <thead><tr><th>State</th>{head.map((h) => <th key={h}>{h}</th>)}<th>Details</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {shown.map((r) => {
                  const it = r.item
                  const menu = editable ? entries(r) : []
                  return (
                    <tr key={`${r.key}/${r.status}/${it?.id}`} className={r.status === 'foreign' ? 'muted-row' : undefined}>
                      <td title={STATUS[r.status].help}><span className="row gap center nowrap"><Led tone={STATUS[r.status].tone} /> {STATUS[r.status].word}</span></td>
                      {cells(r)}
                      <td className="small fold-mid">
                        {r.problem ? <div className="bad-text">{r.problem}</div> : it?.note && <div className={['error', 'conflict'].includes(it.status) ? 'bad-text' : 'muted'}>{it.note}</div>}
                        {it && it.changes.length > 0 && <ul className="integ-notes">{it.changes.map((c) => <li key={c.field}><span className="mono">{c.field}</span>: is {show(c.have)}, wanted {show(c.want)}</li>)}</ul>}
                        {it && it.unmapped.length > 0 && <div className="muted" title="Settings on the NAS that Proxer does not manage. They stay as they are.">not managed: {it.unmapped.join('; ')}</div>}
                        {it?.status === 'ok' && !it.owned && <Badge title="It was there already with these settings. Proxer did not create it and changes it only after you take it over.">not Proxer’s</Badge>}
                      </td>
                      <td className="fold-menu">{menu.length > 0 && <RowMenu of={r.key} entries={menu} />}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {foreign > 0 && (
          <div><button className="link" onClick={() => setShowForeign((v) => !v)}>{showForeign ? 'Hide' : 'Show'} {foreign} not managed by Proxer</button> <span className="muted small">Proxer never touches them. Take one over to manage it here.</span></div>
        )}
      </div>
    </Card>
  )
}

// --- editors ----------------------------------------------------------------------------------------------
function Editor({ kind, spec, isNew, exists, vms, paths, known, taken, onClose, onSave }: {
  kind: NasShareKind; spec: Spec; isNew: boolean; exists: boolean; vms: MachineRef[]; paths: string[]; known: boolean; taken: string[]
  onClose: () => void; onSave: (s: Spec, dataset?: string) => Promise<string | null>
}) {
  const [start] = useState<Spec>(() => ({ ...BLANK[kind], ...spec }))
  const [value, setValue] = useState<Spec>(start)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const dirty = JSON.stringify(value) !== JSON.stringify(start)
  const leave = useDirtyGuard(dirty)
  const patch = (p: Partial<NasDatasetSpec & NasNfsSpec & NasSmbSpec>) => setValue((v) => ({ ...v, ...p }) as Spec)
  const close = () => { if (!dirty || window.confirm('Discard the changes?')) { leave(); onClose() } }
  const name = nameOf(kind, value).trim()
  const twice = taken.some((t) => same(kind, t, name))
  const nfs = value as NasNfsSpec
  const ds = value as NasDatasetSpec
  const complete = kind === 'dataset' ? name.includes('/') && (ds.kind === 'filesystem' || !!ds.size_gib)
    : kind === 'smb' ? !!name && !!(value as NasSmbSpec).path
      : !!name && (nfs.everyone || nfs.machines.length + nfs.clients.length + nfs.networks.length > 0) && (nfs.access !== 'all' || !!nfs.map_user)
  // a share for a folder that is no dataset yet: most of the time the dataset is what is missing
  const path = kind === 'dataset' ? '' : (value as NasNfsSpec | NasSmbSpec).path.trim().replace(/\/+$/, '')
  const missing = isNew && known && !paths.includes(path) ? /^\/mnt\/([^/\s]+(?:\/[^/\s]+)+)$/.exec(path)?.[1] : undefined
  const [withDataset, setWithDataset] = useState(true)
  const submit = async () => {
    setSaving(true)
    leave()
    const problem = await onSave(value, withDataset ? missing : undefined)
    if (problem) { setError(problem); setSaving(false) }
  }
  const what = kind === 'dataset' ? (ds.kind === 'volume' ? 'volume' : 'dataset') : KIND[kind]
  return (
    <Modal title={isNew ? (kind === 'dataset' ? 'New dataset or volume' : `New ${KIND[kind]}`) : `${what[0].toUpperCase()}${what.slice(1)} ${nameOf(kind, start)}`} onClose={close} className="wide">
      <div className="form">
        <ErrorBox error={error} />
        {kind === 'dataset' && <DatasetFields d={ds} isNew={isNew} fixed={!isNew && exists} set={patch} />}
        {kind === 'nfs' && <NfsFields s={nfs} isNew={isNew} vms={vms} paths={paths} set={patch} />}
        {kind === 'smb' && <SmbFields s={value as NasSmbSpec} fixed={!isNew && exists} paths={paths} set={patch} />}
        {missing && <label className="check"><input type="checkbox" checked={withDataset} onChange={(e) => setWithDataset(e.target.checked)} /> <span>Create the dataset <code>{missing}</code> too: the NAS has none there. Untick it when this is a folder inside another dataset.</span></label>}
        {twice && <p className="bad-text small" role="status">{name} is in the list already.</p>}
        <div className="row gap center modal-foot">
          <button className="primary" disabled={!complete || twice || saving || (!isNew && !dirty)} onClick={submit}>{saving ? 'Saving…' : isNew ? `Add ${what}` : 'Save'}</button>
          <button onClick={close}>Cancel</button>
          <span className="muted small">Saved into the connection (one commit). The NAS changes with the next apply.</span>
        </div>
      </div>
    </Modal>
  )
}

function DatasetFields({ d, isNew, fixed, set }: { d: NasDatasetSpec; isNew: boolean; fixed: boolean; set: (p: Partial<NasDatasetSpec>) => void }) {
  const volume = d.kind === 'volume'
  const num = (v: string) => (v ? Math.max(1, Math.round(Number(v))) : null)
  return <>
    <Field label="Kind" hint="A dataset holds files and can be shared. A volume is a block device, for example for iSCSI.">
      <select value={d.kind} disabled={!isNew} onChange={(e) => set(e.target.value === 'volume' ? { kind: 'volume', quota_gib: null, preset: 'generic' } : { kind: 'filesystem', size_gib: null })}>
        <option value="filesystem">Dataset (files)</option>
        <option value="volume">Volume (zvol)</option>
      </select>
    </Field>
    <Field label="Name" hint={isNew ? 'pool/name. Everything above it has to exist or be in the list too.' : 'Fixed: another name is another dataset.'}>
      <input className="mono" value={d.name} disabled={!isNew} placeholder="tank/media" onChange={(e) => set({ name: e.target.value.trim() })} />
    </Field>
    <Field label="Comment (optional)"><input value={d.comment} maxLength={200} onChange={(e) => set({ comment: e.target.value })} /></Field>
    <div className="row gap wrap">
      {volume
        ? <Field label="Size (GiB)" hint="A volume can grow later, never shrink."><input className="num" type="number" min={1} value={d.size_gib ?? ''} onChange={(e) => set({ size_gib: num(e.target.value) })} /></Field>
        : <Field label="Quota (GiB)" hint="The most it may take with everything below it. Empty = no limit."><input className="num" type="number" min={1} value={d.quota_gib ?? ''} onChange={(e) => set({ quota_gib: num(e.target.value) })} /></Field>}
      <Field label="Compression">
        <select value={d.compression} onChange={(e) => set({ compression: e.target.value as NasDatasetSpec['compression'] })}>
          <option value="inherit">as the parent</option><option value="lz4">LZ4 (fast)</option><option value="zstd">ZSTD (smaller)</option><option value="off">off</option>
        </select>
      </Field>
      {!volume && (
        <Field label="Used for" hint={fixed ? 'Only counts when it is created.' : 'Sets the permission model when it is created.'}>
          <select value={d.preset} disabled={fixed} onChange={(e) => set({ preset: e.target.value as NasDatasetSpec['preset'] })}>
            <option value="generic">General</option><option value="nfs">NFS</option><option value="smb">SMB</option><option value="multiprotocol">NFS and SMB</option>
          </select>
        </Field>
      )}
    </div>
    {volume && <label className="check"><input type="checkbox" checked={d.sparse} disabled={fixed} onChange={(e) => set({ sparse: e.target.checked })} /> Thin: take space when it is written, not in advance (only when it is created)</label>}
  </>
}

function PathField({ path, paths, set, disabled }: { path: string; paths: string[]; set: (p: { path: string }) => void; disabled?: boolean }) {
  return (
    <Field label="Path" hint={disabled ? 'Fixed: another path is another share.' : 'A dataset, or a folder in it that exists.'}>
      <input className="mono" list="nas-paths" value={path} disabled={disabled} placeholder="/mnt/tank/media" onChange={(e) => set({ path: e.target.value })} />
      <datalist id="nas-paths">{paths.map((p) => <option key={p} value={p} />)}</datalist>
    </Field>
  )
}

function NfsFields({ s, isNew, vms, paths, set }: { s: NasNfsSpec; isNew: boolean; vms: MachineRef[]; paths: string[]; set: (p: Partial<NasNfsSpec>) => void }) {
  const names = [...new Set([...vms.map((v) => v.name), ...s.machines])]
  return <>
    <PathField path={s.path} paths={paths} set={set} disabled={!isNew} />
    <Field label="Comment (optional)"><input value={s.comment} maxLength={200} onChange={(e) => set({ comment: e.target.value })} /></Field>
    <label className="check"><input type="checkbox" checked={s.everyone} onChange={(e) => set(e.target.checked ? { everyone: true, machines: [], clients: [], networks: [] } : { everyone: false })} /> Everyone who reaches the NAS may mount it</label>
    {!s.everyone && <>
      <fieldset className="nas-machines">
        <legend>Machines of Proxer <span className="muted small">(their current addresses are used)</span></legend>
        {names.length === 0 && <span className="muted small">None yet.</span>}
        {names.map((n) => {
          const vm = vms.find((v) => v.name === n)
          return <label key={n} className="check"><input type="checkbox" checked={s.machines.includes(n)} onChange={(e) => set({ machines: e.target.checked ? [...s.machines, n] : s.machines.filter((m) => m !== n) })} /> {n}{!vm ? <span className="bad-text small">not in the workspace</span> : !vm.address && <span className="muted small">no address yet</span>}</label>
        })}
      </fieldset>
      <div className="row gap wrap">
        <Field label="Networks" hint="One per line."><ListInput className="mono" value={s.networks} placeholder="192.168.1.0/24" onChange={(networks) => set({ networks })} /></Field>
        <Field label="Other clients" hint="Addresses or host names, one per line."><ListInput className="mono" value={s.clients} placeholder="192.168.1.50" onChange={(clients) => set({ clients })} /></Field>
      </div>
    </>}
    <Field label="Rights of the clients" hint={{ squash: 'Users keep their numeric ids; root of a client becomes nobody.', root: 'Root of a client is root on the share. Containers and backups often need it; only for clients you trust.', all: 'Whoever writes, the files belong to this user of the NAS.' }[s.access]}>
      <select value={s.access} onChange={(e) => set({ access: e.target.value as NasNfsSpec['access'], ...(e.target.value !== 'all' && { map_user: null, map_group: null }) })}>
        <option value="squash">Normal (root has no special rights)</option><option value="root">Root stays root</option><option value="all">Everyone acts as one user</option>
      </select>
    </Field>
    {s.access === 'all' && <div className="row gap wrap">
      <Field label="User on the NAS"><input className="mono" value={s.map_user ?? ''} onChange={(e) => set({ map_user: e.target.value.trim() || null })} /></Field>
      <Field label="Group (optional)"><input className="mono" value={s.map_group ?? ''} onChange={(e) => set({ map_group: e.target.value.trim() || null })} /></Field>
    </div>}
    <div className="row gap wrap">
      <label className="check"><input type="checkbox" checked={s.readonly} onChange={(e) => set({ readonly: e.target.checked })} /> Read only</label>
      <label className="check"><input type="checkbox" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
    </div>
  </>
}

function SmbFields({ s, fixed, paths, set }: { s: NasSmbSpec; fixed: boolean; paths: string[]; set: (p: Partial<NasSmbSpec>) => void }) {
  return <>
    <Field label="Name" hint="What people see on the network. Another name is another share: the old one is removed, its files stay."><input value={s.name} placeholder="Media" onChange={(e) => set({ name: e.target.value })} /></Field>
    <PathField path={s.path} paths={paths} set={set} />
    <Field label="Comment (optional)"><input value={s.comment} maxLength={200} onChange={(e) => set({ comment: e.target.value })} /></Field>
    <Field label="Purpose" hint={fixed ? 'Only counts when the share is created.' : undefined}>
      <select value={s.purpose} disabled={fixed} onChange={(e) => set({ purpose: e.target.value as NasSmbSpec['purpose'] })}>
        {Object.entries(PURPOSE).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select>
    </Field>
    <div className="row gap wrap">
      <label className="check"><input type="checkbox" checked={s.readonly} onChange={(e) => set({ readonly: e.target.checked })} /> Read only</label>
      <label className="check"><input type="checkbox" checked={s.browsable} onChange={(e) => set({ browsable: e.target.checked })} /> Listed when people browse the NAS</label>
      <label className="check"><input type="checkbox" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
    </div>
    <p className="muted small">Who may open it: the users and permissions on the NAS. Set them in the TrueNAS web interface.</p>
  </>
}
