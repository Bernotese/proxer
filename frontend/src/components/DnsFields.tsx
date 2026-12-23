import { useState } from 'react'
import { fullName, typeFor } from '../pages/dnsRows'
import type { DnsMachinesOpts, DnsRecordOpts, MachineRef } from '../types'
import { Field } from './ui'

const seconds = (v: string) => (v ? Math.max(1, Math.round(Number(v))) : null)

/** The options of a job step `dns-record`. `vms` left out: an entry of a connection, which has a value and no machine. */
export function DnsRecordFields({ record: r, zone, vms, autoFocus, onChange }: {
  record: DnsRecordOpts; zone: string; vms?: MachineRef[]; autoFocus?: boolean; onChange: (r: DnsRecordOpts) => void
}) {
  const [picked, setMode] = useState<'vm' | 'value'>(vms && (r.vm || !r.value && !r.name) ? 'vm' : 'value')
  // where it points decides; what was picked counts only while that is empty
  const mode = r.vm ? 'vm' : r.value ? 'value' : picked
  // the type follows from the value; one that is written down stays until the value changes
  const set = (patch: Partial<DnsRecordOpts>) => {
    const n = { ...r, ...patch }
    const type = 'value' in patch ? null : n.type
    onChange({ name: n.name ?? '', ...(n.vm ? { vm: n.vm } : n.value ? { value: n.value, ...(type ? { type } : {}) } : {}), ...(n.ttl ? { ttl: n.ttl } : {}) })
  }
  const name = r.name ?? '', at = zone || 'the zone'
  return (
    <>
      <Field label="Name" hint={name.trim() && zone ? `Becomes ${fullName(name, zone)}` : `nas becomes nas.${at}, @ is ${at} itself.`}>
        <input className="mono" autoFocus={autoFocus} value={name} placeholder="nas" onChange={(e) => set({ name: e.target.value })} />
      </Field>
      {vms && (
        <Field label="Points to">
          <select value={mode} onChange={(e) => { setMode(e.target.value as 'vm' | 'value'); set({ vm: null, value: null }) }}>
            <option value="vm">a machine of Proxer</option>
            <option value="value">an address or another name</option>
          </select>
        </Field>
      )}
      {vms && mode === 'vm' ? (
        <Field label="Machine" hint="The record follows its address: the static one, else the one Proxer last saw.">
          <select value={r.vm ?? ''} onChange={(e) => set({ vm: e.target.value || null, value: null })}>
            <option value="" disabled>Choose…</option>
            {r.vm && !vms.some((v) => v.name === r.vm) && <option value={r.vm}>{r.vm} (not in the workspace)</option>}
            {vms.map((v) => <option key={v.name} value={v.name}>{v.name}{v.address ? ` (${v.address})` : ''}</option>)}
          </select>
        </Field>
      ) : (
        <Field label="Address or name" hint={r.value?.trim() ? { A: 'An A record: an IPv4 address.', AAAA: 'An AAAA record: an IPv6 address.', CNAME: 'A CNAME record: another name.' }[r.type ?? typeFor(r.value)] : 'An IPv4 or IPv6 address, or the full name this one stands for.'}>
          <input className="mono" value={r.value ?? ''} placeholder="192.168.1.20" onChange={(e) => { setMode('value'); set({ value: e.target.value, vm: null }) }} />
        </Field>
      )}
      <Field label="TTL in seconds (optional)" hint="Empty: the server’s default."><input className="num" type="number" min={1} value={r.ttl ?? ''} onChange={(e) => set({ ttl: seconds(e.target.value) })} /></Field>
    </>
  )
}

/** The options of a job step `dns-machines`: what the machines are called. Which ones is the step's host scope. */
export function DnsMachinesFields({ rule, zone, onChange }: { rule: DnsMachinesOpts; zone: string; onChange: (r: DnsMachinesOpts) => void }) {
  const set = (patch: Partial<DnsMachinesOpts>) => {
    const n = { ...rule, ...patch }
    onChange({ ...(n.pattern ? { pattern: n.pattern } : {}), ...(n.ttl ? { ttl: n.ttl } : {}) })
  }
  const pattern = rule.pattern || '{name}.{zone}'
  return (
    <>
      <div className="row gap">
        <Field label="Name pattern" hint={`{name} is the machine’s name, {zone} the zone: web01 becomes ${pattern.replace('{name}', 'web01').replace('{zone}', zone || 'zone')}. Further names per machine: its “Further DNS names”.`}>
          <input className="mono" value={rule.pattern ?? ''} placeholder="{name}.{zone}" onChange={(e) => set({ pattern: e.target.value.trim() })} />
        </Field>
        <Field label="TTL (s)" hint="Empty = the server’s default">
          <input className="num" type="number" min={1} value={rule.ttl ?? ''} onChange={(e) => set({ ttl: seconds(e.target.value) })} />
        </Field>
      </div>
      <p className="muted small">The address is the first network card’s static address, else the address Proxer last saw; for a physical host it is the host’s own address when that is an IP. A machine without a known address gets no record; the check says so.</p>
    </>
  )
}
