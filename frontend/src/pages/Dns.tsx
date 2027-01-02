import { useEffect, useMemo, useState } from 'react'
import { ask } from '../components/Confirm'
import { api } from '../api'
import { Badge, Card, ErrorBox, Field, Led, Modal, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { StateFacts, StateRows } from '../components/StateList'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { DnsMachinesFields, DnsRecordFields } from '../components/DnsFields'
import DocsLink from '../components/DocsLink'
import { HostPicker } from '../components/HostPicker'
import { MoveToJob } from '../components/MoveToJob'
import { hrefOf } from '../machines'
import { useRole } from '../me'
import { listStates, useStateList } from '../stateList'
import { changeStep } from '../steps'
import type { DnsConfig, DnsMachinesOpts, DnsRecordOpts, DnsRecordSpec, HostScope, IntegrationDetail, MachineRef, PipelineStep } from '../types'
import ConnectionPage from './ConnectionPage'
import { connectionState, connOf, useConnections } from './connections'
import { DNS_ORDER, dnsRows, fullName, typeFor, type DnsRow, type DnsRowStatus } from './dnsRows'
import { when } from './jobUtils'

/** What the diff calls a record, in the words and lamps of the UI. */
const STATUS: Record<DnsRowStatus, { tone: Tone | 'none'; word: string; help: string }> = {
  conflict: { tone: 'bad', word: 'conflict', help: 'It exists with another value and is not Proxer’s. It is left alone until you take it over.' },
  create: { tone: 'warn', word: 'missing', help: 'Not on the server yet. An apply creates it.' },
  update: { tone: 'drift', word: 'different', help: 'Proxer’s record has another value. An apply updates it.' },
  delete: { tone: 'warn', word: 'to remove', help: 'Proxer created it and nothing wants it any more. An apply removes it.' },
  unchecked: { tone: 'none', word: 'not checked', help: 'Not compared with the server yet. “Apply” puts it there; “Check” only compares.' },
  ok: { tone: 'ok', word: 'ok', help: 'On the server as wanted.' },
  foreign: { tone: 'off', word: 'foreign', help: 'Another record in the zone. Proxer never touches it.' },
}
const recordsOf = (d: IntegrationDetail) => (d.config.records as DnsRecordSpec[] | undefined) ?? []
const zoneOf = (d: IntegrationDetail) => String(d.config.zone ?? '')
/** The job a new record goes into, as a step. */
const JOB = 'dns-records'
/** `job`: the job whose step it is, null for an entry of the connection (its place there: `index`), undefined for a new one. */
type Editing = { conn: string; job?: string | null; index: number; record: DnsRecordOpts }
const isStep = (d: IntegrationDetail, name: string, type: string) => (s: PipelineStep) => {
  const r = s.options as DnsRecordOpts
  return s.action === 'dns-record' && s.target === d.id && fullName(r.name ?? '', zoneOf(d)) === name && (!!r.vm || (r.type ?? typeFor(r.value ?? '')) === type)
}

/** The DNS records of every DNS connection: those of the machines and apps, and the further ones. */
export default function Dns({ only }: { only?: string }) {
  const data = useConnections('dns')
  const [machines, setMachines] = useState<MachineRef[]>([])
  const [editing, setEditing] = useState<Editing | null>(null)
  const [rule, setRule] = useState<IntegrationDetail | null>(null)
  useEffect(() => { api.machines().then(setMachines).catch(() => {}) }, [])
  const { list, replace, setError } = data
  const saveRecords = async (d: IntegrationDetail, records: DnsRecordSpec[]) => replace(await api.saveIntegration({ ...connOf(d), config: { ...d.config, records } }))
  const remove = async (d: IntegrationDetail, row: DnsRow) => {
    if (!await ask(`Remove ${row.name} from the wanted records? The record on the server stays until the next apply, which removes it if it is Proxer’s.`, { action: 'Remove', danger: true })) return
    setError(null)
    try {
      if (row.job) { await changeStep(row.job, isStep(d, row.name, row.type), null); replace(await api.integration(d.id)) }
      else await saveRecords(d, recordsOf(d).filter((_, i) => i !== row.index))
    } catch (e) { setError((e as Error).message) }
  }
  const edit = async (d: IntegrationDetail, row: DnsRow) => {
    if (!row.job) { setEditing({ conn: d.id, job: null, index: row.index, record: recordsOf(d)[row.index] }); return }
    setError(null)
    try {
      const step = (await api.jobDef(row.job)).job.stages.flatMap((s) => s.steps).find(isStep(d, row.name, row.type))
      if (!step) throw new Error(`The job ${row.job} was changed meanwhile. Reload the page.`)
      setEditing({ conn: d.id, job: row.job, index: -1, record: step.options as DnsRecordOpts })
    } catch (e) { setError((e as Error).message) }
  }
  const save = async (start: Editing, d: IntegrationDetail, r: DnsRecordOpts) => {
    const out: DnsRecordOpts = { ...r, name: r.name.trim().toLowerCase(), ...(r.value ? { value: r.value.trim() } : {}) }
    if (start.job === undefined) replace(await api.addDnsRecord(d.id, out))
    else if (start.job === null) {
      const value = out.value ?? ''
      await saveRecords(d, recordsOf(d).map((x, i) => (i === start.index ? { name: out.name, type: out.type ?? typeFor(value), value, ttl: out.ttl ?? null } : x)))
    } else {
      const was = JSON.stringify(start.record)
      await changeStep(start.job, (s) => s.action === 'dns-record' && s.target === d.id && JSON.stringify(s.options) === was, out)
      replace(await api.integration(d.id))
    }
  }
  const adopt = async (d: IntegrationDetail, row: DnsRow) => {
    const it = row.item
    if (!it?.have || !await ask(`Take over ${it.name} (${it.have_type ?? it.type} ${it.have})? Proxer may change this record from then on: the next apply sets it to ${it.want}. Nothing changes right now.`, { action: 'Take over' })) return
    setError(null)
    try { replace(await api.adoptDnsRecord(d.id, { name: it.name, type: it.have_type ?? it.type, expected: it.have })) } catch (e) { setError((e as Error).message) }
  }
  const first = only ?? list?.[0]?.id ?? ''
  return (
    <>
      <ConnectionPage title="DNS records" path="dns" only={only} data={data} kind="dns"
        intro={<>The names of your machines and apps on your DNS servers. <DocsLink to="dns" /></>}
        empty={{ title: 'No DNS server connected', text: 'Pi-hole, AdGuard Home, Technitium, UniFi or Cloudflare: Proxer keeps a record for every machine up to date.' }}
        help={{ check: 'Compare the records on the server with what Proxer wants. Changes nothing.', apply: 'Create and update the records; remove Proxer’s own that are no longer wanted. Conflicts are left alone.' }}
        primary={<button className="primary" onClick={() => setEditing({ conn: first, index: -1, record: { name: '' } })}><Icon name="plus" />New record</button>}>
        {(d) => <Zone detail={d} machines={machines} onEdit={(r) => edit(d, r)} onRule={() => setRule(d)} onMoved={replace} onRemove={(r) => remove(d, r)} onAdopt={(r) => adopt(d, r)} />}
      </ConnectionPage>
      {editing && list && <RecordDialog start={editing} conns={only ? list.filter((d) => d.id === only) : list} machines={machines} onClose={() => setEditing(null)} onSave={(d, r) => save(editing, d, r)} />}
      {rule && <RuleDialog detail={rule} machines={machines} onClose={() => setRule(null)} onSaved={replace} />}
    </>
  )
}

function Zone({ detail: d, machines, onEdit, onRule, onRemove, onAdopt, onMoved }: {
  detail: IntegrationDetail; machines: MachineRef[]; onEdit: (r: DnsRow) => void; onRule: () => void
  onRemove: (r: DnsRow) => void; onAdopt: (r: DnsRow) => void; onMoved: (d: IntegrationDetail) => void
}) {
  const { canWrite } = useRole()
  const [showForeign, setShowForeign] = useState(false)
  const rows = useMemo(() => dnsRows(d), [d])
  const rep = d.dns
  const foreign = rows.filter((r) => r.status === 'foreign').length
  const list = useStateList(rows.filter((r) => r.status !== 'foreign'), (r) => r.status, (r) => r.status === 'ok')
  const others = showForeign ? rows.filter((r) => r.status === 'foreign') : []
  // what the records on the page say themselves is not repeated below them
  const notes = d.notes.filter((n) => !n.name || !rows.some((r) => r.index >= 0 && r.name === n.name && r.note === n.note))
  const entries = (r: DnsRow): MenuEntry[] => [
    ...(r.status === 'conflict' ? [{ label: 'Take over…', icon: 'lock', note: 'Proxer may change this record from then on.', onPick: () => onAdopt(r) }] : []),
    ...(r.index >= 0 || (r.job && r.source === 'record') ? [{ label: 'Edit', icon: 'edit', onPick: () => onEdit(r) }, { label: 'Remove…', icon: 'trash', onPick: () => onRemove(r) }] : []),
  ]
  const machinesHere = !!(d.config as DnsConfig).machines?.enabled
  const move = async () => {
    const { job: _j, moved, ...now } = await api.dnsToJob(d.id)
    onMoved(now)
    return moved
  }
  const from = ({ source: s, job }: DnsRow) => (!s ? '' : s === 'record' ? (job ? <a href={`#/jobs/def/${job}`}>job {job}</a> : 'this connection')
    : s.startsWith('vm:') ? <a href={hrefOf(machines, s.slice(3))}>{s.slice(3)}</a> : s.startsWith('app:') ? <a href={`#/apps/${s.slice(4)}`}>app {s.slice(4)}</a> : s)
  const line = (r: DnsRow) => {
    const s = STATUS[r.status], menu = canWrite ? entries(r) : []
    return (
      <tr key={r.key} className={r.status === 'foreign' ? 'muted-row' : undefined}>
        <td title={s.help}><span className="row gap center nowrap"><Led tone={s.tone} /> {s.word}</span></td>
        <td className="fold-wide"><span className="mono token">{r.name}</span> <span className="muted small">{r.type}</span></td>
        <td>
          <span className="mono token">{r.want ?? r.have ?? '—'}</span>{r.ttl ? <span className="muted small"> for {r.ttl} s</span> : null}
          {r.want && r.have && r.status !== 'ok' && r.status !== 'unchecked' && <div className="small muted">on the server: <span className="mono token">{r.item?.have_type && r.item.have_type !== r.type ? `${r.item.have_type} ` : ''}{r.have}</span></div>}
          {r.note && <div className="small muted">{r.note}</div>}
        </td>
        <td className="small">{from(r)}{r.status === 'ok' && r.item && !r.item.owned && <> <Badge title="The record was there already with this value. Proxer did not create it and will not change or remove it.">not Proxer’s</Badge></>}</td>
        <td className="fold-menu">{menu.length > 0 && <RowMenu of={`${r.name} ${r.type}`} entries={menu} />}</td>
      </tr>
    )
  }
  return (
    <>
      {rep?.error && rep.error !== connectionState(d).why && <div className="error" role="alert"><span>The last {rep.mode} failed: {rep.error}</span></div>}
      {canWrite && <MoveToJob count={recordsOf(d).length + (machinesHere ? 1 : 0)} what={['entry for DNS records', 'entries for DNS records']} job={JOB} where="the DNS server" move={move} />}
      <Card title={<>Zone <span className="mono">{String(d.config.zone ?? '')}</span></>} actions={<span className="muted small">{rep ? `last ${rep.mode} ${when(rep.checked)}` : 'not checked yet'}</span>}>
        <StateFacts of="records" filter={list.filter} onFilter={list.setFilter} states={listStates(DNS_ORDER.filter((x) => x !== 'foreign'), STATUS, list.count)} />
        {rows.length - foreign + others.length === 0 ? <p className="muted">No records wanted and none of Proxer’s on the server.</p> : (
          <table className="table fold">
            <thead><tr><th>State</th><th>Name</th><th>Points to</th><th>From</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              <StateRows list={list} cols={5} fine="as wanted" row={line} />
              {others.map(line)}
            </tbody>
          </table>
        )}
        <p className="muted small">{d.machines_job ? <>The records of the machines are set in the job <a href={`#/jobs/def/${d.machines_job}`}>{d.machines_job}</a>.</>
          : machinesHere ? 'The records of the machines are set in this connection.'
            : <>Machines get no record of their own here. {canWrite && <button className="link" onClick={onRule}>Add records for machines…</button>}</>}</p>
        {foreign > 0 && <p><button className="link" onClick={() => setShowForeign((v) => !v)}>{showForeign ? 'Hide' : 'Show'} {foreign} other record{foreign > 1 ? 's' : ''} in the zone</button> <span className="muted small">Proxer never touches them.</span></p>}
        {notes.length > 0 && <>
          <h3>Left out</h3>
          <ul className="integ-notes small">
            {notes.map((n, i) => <li key={i}>{n.vm ? <a href={hrefOf(machines, n.vm)}>{n.vm}</a> : n.name ? <span className="mono token">{n.name}</span> : null}{(n.vm || n.name) && ': '}{n.note}</li>)}
          </ul>
        </>}
      </Card>
    </>
  )
}

/** One record that does not come from a rule. A new one becomes a step of a job; one that is there changes where it stands. */
function RecordDialog({ start, conns, machines, onClose, onSave }: {
  start: Editing; conns: IntegrationDetail[]; machines: MachineRef[]; onClose: () => void; onSave: (d: IntegrationDetail, r: DnsRecordOpts) => Promise<void>
}) {
  const isNew = start.job === undefined
  const [conn, setConn] = useState(start.conn)
  const [r, setR] = useState(start.record)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const d = conns.find((x) => x.id === conn) ?? conns[0]
  const save = async () => {
    setBusy(true); setError(null)
    try { await onSave(d, r); onClose() } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal title={isNew ? 'New DNS record' : `DNS record ${fullName(start.record.name, zoneOf(d))}`} onClose={onClose}>
      <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }}>
        {isNew && conns.length > 1 && (
          <Field label="Connection"><select value={d.id} onChange={(e) => setConn(e.target.value)}>{conns.map((x) => <option key={x.id} value={x.id}>{x.name || x.id} ({zoneOf(x)})</option>)}</select></Field>
        )}
        <DnsRecordFields record={r} zone={zoneOf(d)} vms={start.job === null ? undefined : machines} autoFocus onChange={setR} />
        <ErrorBox error={error} />
        <div className="row gap center modal-foot">
          <button type="submit" className="primary" disabled={busy || !r.name.trim() || !(r.vm || r.value?.trim())}>{busy ? 'Saving…' : isNew ? 'Add record' : 'Save'}</button>
          <button type="button" onClick={onClose}>Cancel</button>
          <span className="muted small">{start.job === null ? 'Saved into the connection. The server changes with the next apply.' : `${isNew ? 'Becomes' : 'Changes'} a step of the job ${start.job ?? JOB}. The server changes when the job or an apply runs.`}</span>
        </div>
      </form>
    </Modal>
  )
}

/** Records for machines: the step `dns-machines`. */
function RuleDialog({ detail: d, machines, onClose, onSaved }: { detail: IntegrationDetail; machines: MachineRef[]; onClose: () => void; onSaved: (d: IntegrationDetail) => void }) {
  const [hosts, setHosts] = useState<HostScope>({ all: true, names: [], tags: [], exclude: [] })
  const [rule, setRule] = useState<DnsMachinesOpts>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    setBusy(true); setError(null)
    try { onSaved(await api.addDnsMachines(d.id, { hosts, ...rule })); onClose() } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal title={`Records for machines on ${d.name || d.id}`} onClose={onClose} className="wide">
      <div className="form">
        <HostPicker about scope={hosts} vms={machines} onChange={setHosts} />
        <DnsMachinesFields rule={rule} zone={zoneOf(d)} onChange={setRule} />
        <ErrorBox error={error} />
        <div className="row gap center modal-foot">
          <button className="primary" disabled={busy || !(hosts.all || hosts.names.length || hosts.tags.length)} onClick={save}>{busy ? 'Saving…' : 'Add records'}</button>
          <button onClick={onClose}>Cancel</button>
          <span className="muted small">Becomes a step of the job {JOB}. The server changes when the job or an apply runs.</span>
        </div>
      </div>
    </Modal>
  )
}
