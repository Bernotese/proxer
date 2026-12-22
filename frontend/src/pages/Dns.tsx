import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox, Field, Led, Modal, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { hrefOf } from '../machines'
import { useRole } from '../me'
import type { DnsRecordSpec, IntegrationDetail, MachineRef } from '../types'
import ConnectionPage from './ConnectionPage'
import { connOf, useConnections } from './connections'
import { dnsRows, fullName, type DnsRow, type DnsRowStatus } from './dnsRows'
import { DnsSummary } from './Integrations'
import { when } from './jobUtils'

/** What the diff calls a record, in the words and lamps of the UI. */
const STATUS: Record<DnsRowStatus, { tone: Tone | 'none'; word: string; help: string }> = {
  conflict: { tone: 'bad', word: 'conflict', help: 'A record with this name exists, has another value and is not Proxer’s. It is left alone until you take it over.' },
  create: { tone: 'warn', word: 'missing', help: 'Not on the server yet. An apply creates it.' },
  update: { tone: 'drift', word: 'different', help: 'Proxer’s record has another value. An apply updates it.' },
  delete: { tone: 'warn', word: 'to remove', help: 'Proxer created it and nothing wants it any more. An apply removes it.' },
  unchecked: { tone: 'none', word: 'not checked', help: 'Added or changed since the last check. Run Check.' },
  ok: { tone: 'ok', word: 'ok', help: 'On the server as wanted.' },
  foreign: { tone: 'off', word: 'foreign', help: 'Another record in the zone. Proxer never touches it.' },
}
const recordsOf = (d: IntegrationDetail) => (d.config.records as DnsRecordSpec[] | undefined) ?? []
type Editing = { conn: string; index: number; record: DnsRecordSpec }

/** The DNS records of every DNS connection: those of the machines and apps, and the ones written down here. */
export default function Dns({ only }: { only?: string }) {
  const data = useConnections('dns')
  const [machines, setMachines] = useState<MachineRef[]>([])
  const [editing, setEditing] = useState<Editing | null>(null)
  useEffect(() => { api.machines().then(setMachines).catch(() => {}) }, [])
  const { list, replace, setError } = data
  const saveRecords = async (d: IntegrationDetail, records: DnsRecordSpec[]) => replace(await api.saveIntegration({ ...connOf(d), config: { ...d.config, records } }))
  const remove = async (d: IntegrationDetail, row: DnsRow) => {
    if (!confirm(`Remove ${row.name} from the wanted records? The record on the server stays until the next apply, which removes it if it is Proxer’s.`)) return
    setError(null)
    try { await saveRecords(d, recordsOf(d).filter((_, i) => i !== row.index)) } catch (e) { setError((e as Error).message) }
  }
  const adopt = async (d: IntegrationDetail, row: DnsRow) => {
    const it = row.item
    if (!it?.have || !confirm(`Take over ${it.name} (${it.have_type ?? it.type} ${it.have})? Proxer may change this record from then on: the next apply sets it to ${it.want}. Nothing changes right now.`)) return
    setError(null)
    try { replace(await api.adoptDnsRecord(d.id, { name: it.name, type: it.have_type ?? it.type, expected: it.have })) } catch (e) { setError((e as Error).message) }
  }
  const first = only ?? list?.[0]?.id ?? ''
  return (
    <>
      <ConnectionPage title="DNS records" path="dns" only={only} data={data} kind="dns"
        intro="The names of your machines and apps on your DNS servers, and further ones you write down here. A change is saved first and reaches the server with the next apply."
        empty={{ title: 'No DNS server connected', text: 'Connect Pi-hole, AdGuard Home, Technitium, UniFi or Cloudflare, and Proxer keeps a record for every machine up to date.' }}
        help={{ check: 'Compare the records on the server with what Proxer wants. Changes nothing.', apply: 'Create and update the records; remove Proxer’s own that are no longer wanted. Conflicts are left alone.' }}
        primary={<button className="primary" onClick={() => setEditing({ conn: first, index: -1, record: { name: '', type: 'A', value: '', ttl: null } })}><Icon name="plus" />New record</button>}>
        {(d) => <Zone detail={d} machines={machines} onEdit={(index) => setEditing({ conn: d.id, index, record: recordsOf(d)[index] })} onRemove={(r) => remove(d, r)} onAdopt={(r) => adopt(d, r)} />}
      </ConnectionPage>
      {editing && list && <RecordDialog start={editing} conns={only ? list.filter((d) => d.id === only) : list} onClose={() => setEditing(null)} onSave={saveRecords} />}
    </>
  )
}

function Zone({ detail: d, machines, onEdit, onRemove, onAdopt }: {
  detail: IntegrationDetail; machines: MachineRef[]; onEdit: (index: number) => void; onRemove: (r: DnsRow) => void; onAdopt: (r: DnsRow) => void
}) {
  const { canWrite } = useRole()
  const [showForeign, setShowForeign] = useState(false)
  const rows = useMemo(() => dnsRows(d), [d])
  const rep = d.dns
  const foreign = rows.filter((r) => r.status === 'foreign').length
  const shown = showForeign ? rows : rows.filter((r) => r.status !== 'foreign')
  // what the records on the page say themselves is not repeated below them
  const notes = d.notes.filter((n) => !n.name || !rows.some((r) => r.index >= 0 && r.name === n.name && r.note === n.note))
  const entries = (r: DnsRow): MenuEntry[] => [
    ...(r.status === 'conflict' ? [{ label: 'Take over…', icon: 'lock', note: 'Proxer may change this record from then on.', onPick: () => onAdopt(r) }] : []),
    ...(r.index >= 0 ? [{ label: 'Edit', icon: 'edit', onPick: () => onEdit(r.index) }, { label: 'Remove…', icon: 'trash', onPick: () => onRemove(r) }] : []),
  ]
  const from = (s: string | null) => (!s ? '' : s === 'record' ? 'written down here'
    : s.startsWith('vm:') ? <a href={hrefOf(machines, s.slice(3))}>{s.slice(3)}</a> : s.startsWith('app:') ? <a href={`#/apps/${s.slice(4)}`}>app {s.slice(4)}</a> : s)
  return (
    <>
      {rep?.error && rep.error !== d.status?.message && <div className="error" role="alert"><span>The last {rep.mode} failed: {rep.error}</span></div>}
      <Card title={<>Zone <span className="mono">{String(d.config.zone ?? '')}</span></>} actions={<span className="muted small">{rep ? `last ${rep.mode} ${when(rep.checked)}` : 'not checked yet'}</span>}>
        {rep && <DnsSummary counts={rep.counts} />}
        {shown.length === 0 ? <p className="muted">No records wanted and none of Proxer’s on the server.</p> : (
          <table className="table fold">
            <thead><tr><th>State</th><th>Name</th><th>Points to</th><th>From</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {shown.map((r) => {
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
                    <td className="small">{from(r.source)}{r.status === 'ok' && r.item && !r.item.owned && <> <Badge title="The record was there already with this value. Proxer did not create it and will not change or remove it.">not Proxer’s</Badge></>}</td>
                    <td className="fold-menu">{menu.length > 0 && <RowMenu of={`${r.name} ${r.type}`} entries={menu} />}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {foreign > 0 && <p><button className="link" onClick={() => setShowForeign((v) => !v)}>{showForeign ? 'Hide' : 'Show'} {foreign} other record{foreign > 1 ? 's' : ''} in the zone</button> <span className="muted small">Proxer never touches them.</span></p>}
        {notes.length > 0 && <>
          <h4>Left out</h4>
          <ul className="integ-notes small">
            {notes.map((n, i) => <li key={i}>{n.vm ? <a href={hrefOf(machines, n.vm)}>{n.vm}</a> : n.name ? <span className="mono token">{n.name}</span> : null}{(n.vm || n.name) && ': '}{n.note}</li>)}
          </ul>
        </>}
      </Card>
    </>
  )
}

/** One record that does not come from a machine. Saved into its connection (one commit). */
function RecordDialog({ start, conns, onClose, onSave }: { start: Editing; conns: IntegrationDetail[]; onClose: () => void; onSave: (d: IntegrationDetail, records: DnsRecordSpec[]) => Promise<void> }) {
  const isNew = start.index < 0
  const [conn, setConn] = useState(start.conn)
  const [r, setR] = useState<DnsRecordSpec>(start.record)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const d = conns.find((x) => x.id === conn) ?? conns[0]
  const zone = String(d?.config.zone ?? '')
  const set = (patch: Partial<DnsRecordSpec>) => setR({ ...r, ...patch })
  const save = async () => {
    setBusy(true); setError(null)
    const out = { ...r, name: r.name.trim().toLowerCase(), value: r.value.trim() }
    const have = recordsOf(d)
    try { await onSave(d, isNew ? [...have, out] : have.map((x, i) => (i === start.index ? out : x))); onClose() } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal title={isNew ? 'New DNS record' : `DNS record ${fullName(start.record.name, zone)}`} onClose={onClose}>
      <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }}>
        {isNew && conns.length > 1 && (
          <Field label="Connection"><select value={d.id} onChange={(e) => setConn(e.target.value)}>{conns.map((x) => <option key={x.id} value={x.id}>{x.name || x.id} ({String(x.config.zone)})</option>)}</select></Field>
        )}
        <Field label="Name" hint={r.name.trim() ? `Becomes ${fullName(r.name, zone)}` : `nas becomes nas.${zone}, @ is ${zone} itself.`}><input className="mono" autoFocus value={r.name} placeholder="nas" onChange={(e) => set({ name: e.target.value })} /></Field>
        <Field label="Type">
          <select value={r.type} onChange={(e) => set({ type: e.target.value as DnsRecordSpec['type'] })}>
            <option value="A">A: an IPv4 address</option><option value="AAAA">AAAA: an IPv6 address</option><option value="CNAME">CNAME: another name</option>
          </select>
        </Field>
        <Field label="Points to"><input className="mono" value={r.value} placeholder={r.type === 'CNAME' ? `web01.${zone}` : r.type === 'AAAA' ? 'fd00::20' : '192.168.1.20'} onChange={(e) => set({ value: e.target.value })} /></Field>
        <Field label="TTL in seconds (optional)" hint="Empty: the server’s default."><input className="num" type="number" min={1} value={r.ttl ?? ''} onChange={(e) => set({ ttl: e.target.value ? Number(e.target.value) : null })} /></Field>
        <ErrorBox error={error} />
        <div className="row gap center modal-foot">
          <button type="submit" className="primary" disabled={busy || !r.name.trim() || !r.value.trim()}>{busy ? 'Saving…' : isNew ? 'Add record' : 'Save'}</button>
          <button type="button" onClick={onClose}>Cancel</button>
          <span className="muted small">The server changes with the next apply.</span>
        </div>
      </form>
    </Modal>
  )
}
