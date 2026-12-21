import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { useRole } from '../me'
import { subnetOf } from '../subnets'
import type { Network, SubnetOut } from '../types'
import { ErrorBox, Field } from './ui'

/** Fills a static network card from a subnet: the next free address, and gateway, bridge and VLAN of that network. */
export default function SubnetPick({ nets, index, onPick }: { nets: Network[]; index: number; onPick: (patch: Partial<Network>) => void }) {
  const { limited } = useRole()
  const [subnets, setSubnets] = useState<SubnetOut[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState('')
  // the answer takes a second: what was edited meanwhile must not be written over
  const pick = useRef(onPick)
  useEffect(() => { pick.current = onPick })
  useEffect(() => {
    if (!limited) api.subnets().then((r) => setSubnets(r.subnets)).catch(() => {})  // without them the fields are typed
  }, [limited])

  const current = subnetOf(nets[index].address, subnets)
  const usable = subnets.filter((s) => s.ranges.length > 0 || s.id === current?.id)
  if (!usable.length) return null
  const take = async (id: string) => {
    setBusy(true); setError(null); setNote('')
    try {
      const r = await api.nextAddress(id, nets.flatMap((n) => (n.mode === 'static' && n.address ? [n.address.split('/')[0]] : [])))
      pick.current({ address: r.addresses[0], gateway: index === 0 ? r.gateway : null, bridge: r.bridge, vlan: r.vlan })
      if (r.answered.length) setNote(`Left out because something answers there: ${r.answered.join(', ')}`)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <div>
      <div className="row gap center">
        <Field label="Subnet" hint="Fills in the next free address, gateway, bridge and VLAN">
          <select value={current?.id ?? ''} disabled={busy} onChange={(e) => { if (e.target.value) void take(e.target.value) }}>
            <option value="">{nets[index].address ? 'none of the subnets' : 'choose…'}</option>
            {usable.map((s) => <option key={s.id} value={s.id} disabled={!s.ranges.length}>{s.name || s.id} ({s.cidr}, {s.usage.free} free)</option>)}
          </select>
        </Field>
        {!!current?.ranges.length && <button type="button" disabled={busy} onClick={() => take(current.id)}>{busy ? 'Looking…' : 'Next free address'}</button>}
        {busy && !current && <span className="muted small">Looking for a free address…</span>}
      </div>
      <ErrorBox error={error} />
      {note && <p className="muted small">{note}</p>}
    </div>
  )
}
