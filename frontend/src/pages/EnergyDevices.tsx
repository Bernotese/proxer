import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { Icon } from '../components/icons'
import { Card, ErrorBox, Field, FormArea, Led, PageSkeleton, ReadOnlyNote } from '../components/ui'
import { EnergyViews } from '../components/Views'
import { lacks, measuredOf, measuredValue, meterId, partnerOf } from '../energy'
import { useRole } from '../me'
import { useDirtyGuard } from '../router'
import type { EnergyConfig, EnergyMeterSpec, EnergySensor, IntegrationOut } from '../types'
import { NoSource } from './Energy'

type Row = EnergyMeterSpec & { row: number }
type Draft = { price: string; currency: string; meters: Row[] }
type Things = { nodes: string[]; hosts: string[]; connections: { id: string; name: string }[] }
type Sensors = Record<string, { sensors: EnergySensor[]; error: string | null }>

let rows = 0
const draftOf = (c: EnergyConfig): Draft => ({ price: c.price === null ? '' : String(c.price), currency: c.currency, meters: c.meters.map((m) => ({ ...m, row: ++rows })) })
/** energy.yaml for the form: a new row gets its id here, one that is saved keeps it. */
function configOf(d: Draft): EnergyConfig {
  const ids = d.meters.map((m) => m.id).filter(Boolean)
  return { price: d.price.trim() === '' ? null : Number(d.price), currency: d.currency, meters: d.meters.map(({ row: _, ...m }) => {
    const id = m.id || meterId(m, ids)
    ids.push(id)
    return { ...m, id }
  }) }
}
/** The value in the unit of the sensor: it may be kW or Wh. */
const said = (s: EnergySensor) => (s.value === null ? 'no value now' : `${s.value.toLocaleString(undefined, { maximumFractionDigits: Math.abs(s.value) < 10 ? 3 : 0 })} ${s.unit}`)

/** Which plug measures which device, and what a kilowatt hour costs. */
export default function EnergyDevices() {
  const { canWrite, role } = useRole()
  const [draft, setDraft] = useState<Draft | null>(null)
  const [clean, setClean] = useState('')
  const [sources, setSources] = useState<IntegrationOut[]>([])
  const [things, setThings] = useState<Things>({ nodes: [], hosts: [], connections: [] })
  const [sensors, setSensors] = useState<Sensors>({})
  const [broken, setBroken] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const dirty = !!draft && JSON.stringify(draft) !== clean
  useDirtyGuard(dirty && canWrite)
  const take = (c: EnergyConfig) => { const d = draftOf(c); setDraft(d); setClean(JSON.stringify(d)) }

  const ask = (id: string) => {
    setSensors((s) => { const { [id]: _, ...rest } = s; return rest })
    api.energySensors(id).then((r) => setSensors((s) => ({ ...s, [id]: { sensors: r.sensors, error: null } })))
      .catch((e) => setSensors((s) => ({ ...s, [id]: { sensors: [], error: (e as Error).message } })))
  }
  useEffect(() => {
    Promise.all([api.energyConfig(), api.integrations()]).then(([c, i]) => {
      const mine = i.integrations.filter((x) => x.capabilities.includes('energy'))
      setSources(mine)
      setThings((t) => ({ ...t, connections: i.integrations.filter((x) => !mine.includes(x)).map((x) => ({ id: x.id, name: x.name || x.id })) }))
      setBroken(c.error); take(c.config)
      for (const s of mine) ask(s.id)
    }).catch((e) => setError((e as Error).message))
    // without them there is still "something else": a Proxmox that does not answer must not stop the form
    api.nodes().then((r) => setThings((t) => ({ ...t, nodes: (r.nodes ?? []).map((n) => String(n.node ?? '')).filter(Boolean).sort() }))).catch(() => {})
    api.machines().then((r) => setThings((t) => ({ ...t, hosts: r.filter((m) => m.kind === 'host').map((m) => m.name) }))).catch(() => {})
  }, [])

  if (!draft) return error ? <><header className="page-head"><h1>Energy</h1></header><ErrorBox error={error} /></> : <PageSkeleton title="Energy" />
  const set = (patch: Partial<Draft>) => { setDraft({ ...draft, ...patch }); setSaved(false) }
  const change = (row: number, m: Row | null) => set({ meters: draft.meters.flatMap((x) => (x.row !== row ? [x] : m ? [m] : [])) })
  const price = draft.price.trim() === '' ? 0 : Number(draft.price)
  const ok = price >= 0 && price <= 100 && /^[A-Z]{3}$/.test(draft.currency) && draft.meters.every((m) => !lacks(m))
  const save = async () => {
    setSaving(true); setError(null)
    try { const r = await api.saveEnergyConfig(configOf(draft)); take(r.config); setBroken(r.error); setSaved(true) }
    catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const head = (
    <header className="page-head">
      <div><h1>Energy</h1><p className="muted">Which plug measures what, and the price. Nothing changes in Home Assistant. <DocsLink to="services" /></p></div>
      <EnergyViews at="energy/devices" />
    </header>
  )
  if (!sources.length && !draft.meters.length && !broken) return <>{head}<NoSource connected={false} /></>
  return (
    <>
      {head}
      <ErrorBox error={error ?? (broken && `${broken} Saving here writes it anew.`)} />
      {sources.map((s) => sensors[s.id]?.error && (
        <div key={s.id} className="needs-module" role="alert"><Led tone="bad" /><span className="grow"><strong>{s.name || s.id}</strong>: its sensors could not be read. {sensors[s.id].error}</span>
          <button type="button" className="small" onClick={() => ask(s.id)}>Try again</button><a className="small accent" href={`#/integrations/${encodeURIComponent(s.id)}`}>Open the connection</a></div>
      ))}
      <FormArea readOnly={!canWrite}>
        <div className="stack">
          <Card title="Price of electricity">
            <div className="row gap en-price">
              <Field label="Price per kWh" hint="Used for the past as well. Empty = no costs.">
                <input type="number" min={0} max={100} step="any" inputMode="decimal" value={draft.price} placeholder="0.30" onChange={(e) => set({ price: e.target.value })} />
              </Field>
              <Field label="Currency" hint="Three letters: EUR, CHF, USD."><input value={draft.currency} maxLength={3} onChange={(e) => set({ currency: e.target.value.toUpperCase().replace(/[^A-Z]/g, '') })} /></Field>
            </div>
          </Card>
          <Card title="Plugs">
            <p className="muted">One device per plug: what else hangs on it is counted as well.</p>
            {draft.meters.map((m) => <Plug key={m.row} m={m} all={draft.meters} sources={sources} sensors={sensors} things={things} onChange={(x) => change(m.row, x)} />)}
            {canWrite && <button type="button" className="en-add" onClick={() => set({ meters: [...draft.meters, { row: ++rows, id: '', name: '', connection: sources[0]?.id ?? '', power: null, energy: null, measures: { kind: 'node', id: '' } }] })}
              disabled={!sources.length}><Icon name="plus" />Add a plug</button>}
          </Card>
        </div>
        <div className="row gap center form-actions">
          {canWrite ? <><button type="button" className="primary" disabled={!ok || saving || !(dirty || broken)} onClick={save}>{saving ? 'Saving…' : 'Save'}</button>
            {dirty ? <span className="muted small">{ok ? 'Unsaved changes.' : 'Something is missing above.'}</span> : saved && <span className="status-line en-line" role="status"><Led tone="ok" />Saved. <a className="text-link" href="#/energy">See what they use</a></span>}</>
            : <ReadOnlyNote role={role} />}
        </div>
      </FormArea>
    </>
  )
}

function Plug({ m, all, sources, sensors, things, onChange }: { m: Row; all: Row[]; sources: IntegrationOut[]; sensors: Sensors; things: Things; onChange: (m: Row | null) => void }) {
  const there = sensors[m.connection]
  // a sensor belongs to one plug: what another row has cannot be chosen again
  const taken = useMemo(() => new Set(all.filter((x) => x.row !== m.row && x.connection === m.connection).flatMap((x) => [x.power, x.energy]).filter((e): e is string => !!e)), [all, m.row, m.connection])
  const value = measuredValue(m.measures)
  const groups: [string, { value: string; name: string }[]][] = [
    ['Proxmox', things.nodes.map((n) => ({ value: `node:${n}`, name: n }))],
    ['Hardware', things.hosts.map((n) => ({ value: `machine:${n}`, name: n }))],
    ['External services', things.connections.map((c) => ({ value: `connection:${c.id}`, name: c.name }))],
  ]
  const known = value === '' || value === 'other:' || groups.some(([, g]) => g.some((o) => o.value === value))
  const named = groups.flatMap(([, g]) => g).find((o) => o.value === value)?.name || m.measures.id
  const pick = (kind: EnergySensor['kind'], entity: string) => {
    const other = kind === 'power' ? 'energy' : 'power'
    const next = { ...m, [kind]: entity || null }
    if (entity && !m[other]) next[other] = partnerOf(entity, other, there?.sensors ?? [], taken)
    onChange(next)
  }
  const missing = lacks(m)
  const one = (kind: EnergySensor['kind']) => {
    const list = (there?.sensors ?? []).filter((s) => s.kind === kind), now = m[kind], s = list.find((x) => x.entity === now)
    return (
      <Field label={kind === 'power' ? 'Power (now)' : 'Energy (kWh)'} hint={
        now && there && !there.error && !s ? <span className="warn-text">Home Assistant has no such sensor any more.</span>
          : s && !s.history && (kind === 'energy' || !m.energy) ? <span className="warn-text">Home Assistant keeps no history of it, so there will be no kWh.</span>
            : kind === 'energy' && !now ? 'None: the kWh are calculated from the power.' : undefined}>
        <select value={now ?? ''} onChange={(e) => pick(kind, e.target.value)}>
          <option value="">{there ? 'None' : 'Loading…'}</option>
          {now && !s && <option value={now}>{now}</option>}
          {list.map((x) => <option key={x.entity} value={x.entity} disabled={taken.has(x.entity)}>{x.name} ({taken.has(x.entity) ? 'in use' : said(x)})</option>)}
        </select>
      </Field>
    )
  }
  return (
    <div className="en-plug" role="group" aria-label={m.name || named || 'New plug'}>
      <div className="row gap">
        <Field label="What is behind it">
          <select value={value} onChange={(e) => onChange({ ...m, measures: measuredOf(e.target.value) })}>
            <option value="">Choose…</option>
            {!known && <option value={value}>{m.measures.id}</option>}
            {groups.map(([g, list]) => list.length > 0 && <optgroup key={g} label={g}>{list.map((o) => <option key={o.value} value={o.value}>{o.name}</option>)}</optgroup>)}
            <option value="other:">Something else</option>
          </select>
        </Field>
        <Field label={m.measures.kind === 'other' ? 'Name' : 'Name (optional)'}><input value={m.name} maxLength={80} placeholder={m.measures.kind === 'other' ? 'Switch in the cellar' : named} onChange={(e) => onChange({ ...m, name: e.target.value })} /></Field>
        {(sources.length > 1 || !sources.some((s) => s.id === m.connection)) && (
          <Field label="Measured by"><select value={m.connection} onChange={(e) => onChange({ ...m, connection: e.target.value, power: null, energy: null })}>
            {!sources.some((s) => s.id === m.connection) && <option value={m.connection}>{m.connection}</option>}
            {sources.map((s) => <option key={s.id} value={s.id}>{s.name || s.id}</option>)}</select></Field>
        )}
        <button type="button" className="en-remove" title="Remove" aria-label={`Remove ${m.name || named || 'this plug'}`} onClick={() => onChange(null)}><Icon name="trash" /></button>
      </div>
      <div className="row gap">{one('power')}{one('energy')}</div>
      {missing && <p className="muted small en-line">{missing}</p>}
    </div>
  )
}
