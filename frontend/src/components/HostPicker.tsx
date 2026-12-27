import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import type { HostPreview, HostScope, MachineRef } from '../types'
import { Field } from './ui'

function ChipInput({ values, options, placeholder, onChange }: { values: string[]; options: string[]; placeholder: string; onChange: (v: string[]) => void }) {
  const rest = options.filter((x) => !values.includes(x))
  return (
    <div className="chips center">
      {values.map((v) => <span key={v} className="chip">{v} <button className="link" onClick={() => onChange(values.filter((x) => x !== v))}>×</button></span>)}
      <select value="" onChange={(e) => e.target.value && onChange([...values, e.target.value])}>
        <option value="">{placeholder}</option>
        {rest.map((x) => <option key={x} value={x}>{x}</option>)}
      </select>
    </div>
  )
}

/** Which machines a step is about, with those it matches now. `about`: they are not worked on, so one that is off counts too. */
export function HostPicker({ scope, vms, about, onChange }: { scope: HostScope; vms: MachineRef[]; about?: boolean; onChange: (s: HostScope) => void }) {
  const [preview, setPreview] = useState<HostPreview | null>(null)
  const names = vms.map((v) => v.name)
  const tags = useMemo(() => [...new Set(vms.flatMap((v) => v.tags))].sort(), [vms])
  const key = JSON.stringify(scope)
  useEffect(() => {
    let old = false  // an answer about an earlier choice comes too late
    const t = window.setTimeout(() => api.previewHosts(scope).then((p) => { if (!old) setPreview(p) }).catch(() => { if (!old) setPreview(null) }), 250)
    return () => { old = true; window.clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return (
    <div className="host-picker">
      <div className="row gap center">
        <span className="field-label">Machines</span>
        <div className="segmented">
          <button className={scope.all ? 'active' : ''} onClick={() => onChange({ ...scope, all: true })}>All machines</button>
          <button className={!scope.all ? 'active' : ''} onClick={() => onChange({ ...scope, all: false })}>By name / tag</button>
        </div>
      </div>
      {!scope.all && (
        <div className="row gap">
          <Field label="Names"><ChipInput values={scope.names} options={names} placeholder="+ machine" onChange={(v) => onChange({ ...scope, names: v })} /></Field>
          <Field label="Tags"><ChipInput values={scope.tags} options={tags} placeholder="+ tag" onChange={(v) => onChange({ ...scope, tags: v })} /></Field>
        </div>
      )}
      <Field label="Except"><ChipInput values={scope.exclude} options={names} placeholder="+ exclude" onChange={(v) => onChange({ ...scope, exclude: v })} /></Field>
      {preview && (
        <div className="small">
          <span className="muted">Matches now: </span>
          {preview.hosts.length === 0 ? <span className="bad-text">no machine</span> : preview.hosts.map((h) => {
            const skipped = about ? '' : preview.not_started.includes(h) ? 'not started (VM) or disabled (host) in the spec: skipped'
              : preview.not_connected.includes(h) ? 'not connected yet: skipped until its first connection check' : ''
            return <span key={h} className={`chip${skipped ? ' off' : ''}`} title={skipped}>{h}</span>
          })}
          {preview.unknown.length > 0 && <span className="bad-text"> · not in the spec: {preview.unknown.join(', ')}</span>}
        </div>
      )}
    </div>
  )
}
