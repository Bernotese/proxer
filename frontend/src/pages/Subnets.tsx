import { useEffect, useMemo, useState } from 'react'
import { ask } from '../components/Confirm'
import { seen } from '../answers'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { Icon } from '../components/icons'
import { Card, Empty, ErrorBox, Field, FormArea, Led, ListInput, Modal, ReadOnlyNote } from '../components/ui'
import { useRole } from '../me'
import { go, useDirtyGuard } from '../router'
import { USE_LABEL, mapOf } from '../subnets'
import type { MapPart } from '../subnets'
import type { AddressUse, NodesInfo, Subnet, SubnetAddress, SubnetList, SubnetOut } from '../types'
import { useConnections } from './connections'
import { namesByAddress } from './dnsRows'
import { when } from './jobUtils'

const ID_RE = /^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?$/
const blank = (): Subnet => ({ id: '', name: '', description: '', cidr: '', gateway: null, bridge: null, vlan: null, ranges: [], dhcp: [], reserved: [] })
const spec = ({ id, name, description, cidr, gateway, bridge, vlan, ranges, dhcp, reserved }: Subnet): Subnet =>
  ({ id, name, description, cidr, gateway, bridge, vlan, ranges, dhcp, reserved })
const fail = (set: (m: string) => void) => (e: Error) => set(e.message)

export default function Subnets({ route }: { route: string[] }) {
  if (route[0]) return <Editor key={route[0]} id={route[0] === 'new' ? undefined : route[0]} draft={route[1]} />
  return <List />
}

function List() {
  const { canWrite, role } = useRole()
  const [data, setData] = useState(() => seen<SubnetList>('/api/subnets'))
  const [error, setError] = useState<string | null>(null)
  const { list: dns } = useConnections('dns')  // only for the names: without them the page is still right
  const names = useMemo(() => namesByAddress(dns ?? []), [dns])
  const load = () => api.subnets().then((r) => { setData(r); setError(null) }).catch(fail(setError))
  useEffect(() => { load() }, [])
  const add = <button className="primary" onClick={() => go('/subnets/new')}><Icon name="plus" />New subnet</button>
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Addresses</h1>
          <p>Your subnets, who uses which address, and which ones Proxer may give out.</p>
        </div>
        {canWrite ? add : <ReadOnlyNote role={role} />}
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['subnets']} />
      {Object.entries(data?.broken ?? {}).map(([f, why]) => <p key={f} className="status-line warn-text"><Led tone="warn" /><code>{f}</code> does not load and is skipped: {why}</p>)}
      {data && !data.proxmox.ok && <p className="status-line warn-text"><Led tone="warn" />Proxmox does not answer, so addresses of guests outside Proxer may be missing: {data.proxmox.error}</p>}
      <div className="stack">
        {data && !data.subnets.length && (
          <Card>
            <Empty title="No subnets yet" action={canWrite ? add : undefined}>
              Name your network and a range your router does not hand out. New machines then get their address from it with one click.
            </Empty>
          </Card>
        )}
        {data?.subnets.map((s) => <SubnetCard key={s.id} subnet={s} names={names} onChange={load} />)}
        {data && (data.suggestions.length > 0 || data.outside.length > 0) && (
          <Card title="Not in a subnet">
            {data.suggestions.map((n) => (
              <div key={n.cidr} className="row gap center">
                <span><code>{n.cidr}</code>{n.bridge ? <> on {n.bridge}</> : null}</span>
                {canWrite && <button className="small" onClick={() => go(`/subnets/new/${encodeURIComponent(n.cidr)}`)}><Icon name="plus" />Create this subnet</button>}
              </div>
            ))}
            {data.outside.length > 0 && <p className="muted small">Static addresses outside every subnet: {data.outside.map((o, i) => <span key={`${o.machine}-${o.card}`}>{i > 0 && ', '}<a href={`#/vms/${o.machine}`}>{o.machine}</a> {o.address}</span>)}</p>}
          </Card>
        )}
      </div>
    </>
  )
}

function SubnetCard({ subnet: s, names, onChange }: { subnet: SubnetOut; names: Map<string, string[]>; onChange: () => Promise<void> }) {
  const { canWrite } = useRole()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [reserving, setReserving] = useState<string | null>(null)  // the address the dialog starts with
  const run = async (what: () => Promise<unknown>) => {
    setBusy(true); setError(null)
    try { await what(); await onChange() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const release = async (address: string) => { if (await ask(`Release ${address}? Proxer may then assign it to a machine.`, { action: 'Release', danger: true })) void run(() => api.releaseAddress(s.id, address)) }
  const { size, free, next } = s.usage
  const spans = s.reserved.filter((r) => r.address.includes('-'))
  const facts = [s.gateway && `gateway ${s.gateway}`, s.bridge, s.vlan && `VLAN ${s.vlan}`, s.dhcp.length > 0 && `DHCP ${s.dhcp.join(', ')}`].filter(Boolean)
  return (
    <Card className="subnet-card" title={<>{s.name || s.id} <span className="mono muted small">{s.cidr}</span></>} actions={canWrite ? (
      <div className="row gap wrap">
        <button disabled={busy} title="Ask every address once whether something answers (a few seconds)" onClick={() => run(() => api.scanSubnet(s.id))}><Icon name="search" />{busy ? 'Working…' : 'Scan'}</button>
        <button disabled={busy} onClick={() => setReserving('')}><Icon name="lock" />Reserve address</button>
        <button onClick={() => go(`/subnets/${encodeURIComponent(s.id)}`)}><Icon name="edit" />Edit</button>
      </div>
    ) : undefined}>
      {s.description && <p>{s.description}</p>}
      <p className="muted small">{[...facts, s.scan && `scanned ${when(s.scan.at)}`].filter(Boolean).join(', ')}</p>
      <ErrorBox error={error} />
      <AddressMap subnet={s} text={size > 0 ? `${free} of ${size} free${next ? `, next ${next}` : ''}` : 'No range to assign from: Proxer only shows this subnet.'} />
      {(s.addresses.length > 0 || spans.length > 0) && (
          <table className="table fold">
            <thead><tr><th>Address</th><th>Used by</th><th>DNS name</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {s.addresses.map((a) => <AddressRow key={a.address} row={a} names={names.get(a.address) ?? []} canWrite={canWrite && !busy} onRelease={release} onReserve={setReserving} />)}
              {spans.map((r) => (
                <tr key={r.address}>
                  <td><span className="ip nowrap">{r.address}</span></td>
                  <td>{r.note || 'reserved'} <span className="muted small">reserved range</span></td>
                  <td />
                  <td className="fold-end">{canWrite && <button className="small" disabled={busy} onClick={() => release(r.address)}>Release</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
      )}
      {reserving !== null && <ReserveDialog subnet={s} address={reserving} onClose={() => setReserving(null)} onDone={() => { setReserving(null); void onChange() }} />}
    </Card>
  )
}

const LINK: Record<string, string> = { machine: 'vms', seen: 'vms', host: 'hosts' }

/** Where in the network the ranges and the used addresses lie. What it shows is in the table too, so it is one picture for a screen reader. */
function AddressMap({ subnet, text }: { subnet: SubnetOut; text: string }) {
  const { parts, ticks } = mapOf(subnet)
  const kinds = new Set(parts.map((p) => p.kind))
  return (
    <div className="amap">
      <p className="amap-text">{text}</p>
      <div className="amap-bar" role="img" aria-label={`${subnet.cidr}: ${text}, ${subnet.addresses.length} addresses in use`}>
        {parts.map((p, i) => <span key={i} className={`amap-part ${p.kind}`} style={{ left: `${p.left}%`, width: `${p.width}%` }} title={p.title} />)}
      </div>
      <div className="amap-ticks" aria-hidden>{ticks.map((t, i) => <span key={i}>{t}</span>)}</div>
      <p className="amap-key" aria-hidden>{KEY.filter(([k]) => kinds.has(k)).map(([k, word]) => <span key={k}><i className={k} />{word}</span>)}</p>
    </div>
  )
}
const KEY: [MapPart['kind'], string][] = [['used', 'in use'], ['problem', 'used twice or inside DHCP'], ['unknown', 'unknown device'], ['reserved', 'reserved'], ['assigns', 'Proxer assigns from here'], ['dhcp', 'DHCP of the router']]

function AddressRow({ row, names, canWrite, onRelease, onReserve }: { row: SubnetAddress; names: string[]; canWrite: boolean; onRelease: (a: string) => void; onReserve: (a: string) => void }) {
  const has = (kind: string) => row.uses.some((u) => u.kind === kind)
  const who = (u: AddressUse) => (LINK[u.kind] ? <a href={`#/${LINK[u.kind]}/${encodeURIComponent(u.name)}`}>{u.name}</a> : u.name)
  return (
    <tr>
      <td><span className="ip nowrap">{row.address}</span></td>
      <td>
        {row.uses.map((u) => <div key={`${u.kind}-${u.name}-${u.note}`}>{who(u)} <span className="muted small">{USE_LABEL[u.kind] ?? u.kind}{u.note ? `, ${u.note}` : ''}</span></div>)}
        {row.problem && <div className="warn-text small"><Led tone="warn" /> {row.problem}</div>}
      </td>
      <td className="mono small token">{names.map((n) => <div key={n}>{n}</div>)}</td>
      <td className="fold-end">
        {canWrite && has('reserved') && <button className="small" onClick={() => onRelease(row.address)}>Release</button>}
        {canWrite && has('answers') && <button className="small" onClick={() => onReserve(row.address)}>Reserve</button>}
      </td>
    </tr>
  )
}

function ReserveDialog({ subnet, address, onClose, onDone }: { subnet: SubnetOut; address: string; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState('')
  const [addr, setAddr] = useState(address)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    setBusy(true); setError(null)
    try { await api.reserveAddress(subnet.id, note.trim(), addr.trim()); onDone() } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal title={`Reserve an address in ${subnet.name || subnet.id}`} onClose={onClose}>
      <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }}>
        <Field label="What for"><input value={note} autoFocus maxLength={200} placeholder="Printer" onChange={(e) => setNote(e.target.value)} /></Field>
        <Field label="Address or range" hint="Empty takes the next free one."><input className="mono" value={addr} placeholder={subnet.usage.next ?? ''} onChange={(e) => setAddr(e.target.value)} /></Field>
        <ErrorBox error={error} />
        <div className="row gap">
          <button type="submit" className="primary" disabled={busy || !note.trim()}>{busy ? 'Reserving…' : 'Reserve'}</button>
          <button type="button" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Modal>
  )
}

/** `draft`: the network of a suggestion a new subnet starts with. */
function Editor({ id, draft }: { id?: string; draft?: string }) {
  const { canWrite, role } = useRole()
  const [net, setNet] = useState<Subnet | null>(id ? null : { ...blank(), cidr: draft ?? '' })
  const [saved, setSaved] = useState(id ? '' : JSON.stringify(blank()))
  const [nodes, setNodes] = useState<NodesInfo | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (id) api.subnet(id).then((s) => { setNet(spec(s)); setSaved(JSON.stringify(spec(s))) }).catch(fail(setError))
    else if (draft) {
      api.subnets().then((r) => {
        const found = r.suggestions.find((n) => n.cidr === draft)
        if (found) setNet((n) => n && { ...n, gateway: n.gateway ?? found.gateway, bridge: n.bridge ?? found.bridge, vlan: n.vlan ?? found.vlan })
      }).catch(() => {})
    }
    api.nodes().then(setNodes).catch(() => {})
  }, [id, draft])
  const dirty = !!net && JSON.stringify(net) !== saved
  const leave = useDirtyGuard(dirty && canWrite)
  if (!net) return <><header className="page-head"><div><h1>Subnet</h1></div></header><ErrorBox error={error} /></>
  const set = (patch: Partial<Subnet>) => setNet({ ...net, ...patch })
  const idError = !id && net.id && (!ID_RE.test(net.id) || net.id === 'new' || net.id === 'edit') ? 'Lowercase letters, digits, dots and dashes.' : ''
  const bridges = [...new Set([...(nodes?.bridges ?? []), ...(net.bridge ? [net.bridge] : [])])]
  const save = async () => {
    setBusy(true); setError(null)
    try { await api.saveSubnet(net, !id); leave(); go('/subnets') } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const remove = async () => {
    if (!id || !await ask(`Remove the subnet ${id} with its ranges and reservations? Machines keep their addresses.`, { action: 'Remove', danger: true })) return
    try { await api.deleteSubnet(id); leave(); go('/subnets') } catch (e) { setError((e as Error).message) }
  }
  return (
    <>
      <header className="page-head">
        <div>
          <h1>{id ? `Subnet ${net.name || id}` : 'New subnet'}</h1>
          <p>Saving changes no machine: each keeps the address in its own file. <a href="#/subnets">All subnets</a></p>
        </div>
        {canWrite ? (
          <div className="row gap">
            {id && <button className="danger" onClick={remove}><Icon name="trash" />Remove</button>}
            <button className="primary" disabled={!net.id || !!idError || !net.cidr || busy || !dirty} onClick={save}>{dirty || !id ? 'Save & commit •' : 'Saved'}</button>
          </div>
        ) : <ReadOnlyNote role={role} />}
      </header>
      <ErrorBox error={error} />
      <FormArea readOnly={!canWrite}>
        <div className="split">
          <Card title="Network">
            <div className="form">
              {!id && <Field label="ID" hint={idError || 'Names the file subnets/<id>.yaml.'}><input className="mono" value={net.id} placeholder="lan" autoFocus onChange={(e) => set({ id: e.target.value.trim() })} /></Field>}
              <Field label="Name"><input value={net.name} placeholder="Home network" onChange={(e) => set({ name: e.target.value })} /></Field>
              <Field label="Network (CIDR)"><input className="mono" value={net.cidr} placeholder="192.168.1.0/24" onChange={(e) => set({ cidr: e.target.value.trim() })} /></Field>
              <Field label="Gateway" hint="Set on a machine's first card. Empty for a network without a way out."><input className="mono" value={net.gateway ?? ''} placeholder="192.168.1.1" onChange={(e) => set({ gateway: e.target.value.trim() || null })} /></Field>
              <div className="row gap">
                <Field label="Bridge">
                  <select value={net.bridge ?? ''} onChange={(e) => set({ bridge: e.target.value || null })}>
                    <option value="">default bridge</option>
                    {bridges.map((b) => <option key={b} value={b}>{b}</option>)}
                  </select>
                </Field>
                <Field label="VLAN tag"><input type="number" min={1} max={4094} value={net.vlan ?? ''} onChange={(e) => set({ vlan: e.target.value ? Number(e.target.value) : null })} /></Field>
              </div>
              <Field label="Description"><input value={net.description} onChange={(e) => set({ description: e.target.value })} /></Field>
            </div>
          </Card>
          <Card title="Addresses">
            <div className="form">
              <Field label="Proxer assigns from" hint="One range per line, used in this order. Short form: 192.168.1.50-99.">
                <ListInput rows={3} className="mono" value={net.ranges} placeholder="192.168.1.50-192.168.1.99" onChange={(ranges) => set({ ranges })} />
              </Field>
              <Field label="DHCP range of your router" hint="Proxer never assigns from here and warns about static addresses inside it.">
                <ListInput rows={2} className="mono" value={net.dhcp} placeholder="192.168.1.100-192.168.1.199" onChange={(dhcp) => set({ dhcp })} />
              </Field>
              <p className="muted small">Single devices such as a printer are reserved on the <a href="#/subnets">Addresses</a> page{net.reserved.length > 0 ? ` (${net.reserved.length} so far)` : ''}.</p>
            </div>
          </Card>
        </div>
      </FormArea>
    </>
  )
}
