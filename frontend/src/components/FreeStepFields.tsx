import { useState } from 'react'
import type { CommandOpts, HttpOpts, MachineRef, WaitOpts } from '../types'
import { Field } from './ui'

/** `o` without the values that are empty. */
const clean = <T extends object>(o: T): T => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== '' && !(typeof v === 'object' && v !== null && Object.keys(v).length === 0))) as T
const whole = (v: string) => (v === '' ? undefined : Number(v))

/** Names with values, one per line: "NAME=value" or "Name: value". What cannot be read is named and not saved. */
function Pairs({ label, hint, sep, value, placeholder, onChange }: {
  label: string; hint: string; sep: '=' | ':'; value: Record<string, string> | undefined; placeholder: string; onChange: (v: Record<string, string>) => void
}) {
  const [typed, setText] = useState('')
  const parse = (all: string) => Object.fromEntries(all.split('\n').filter((l) => l.indexOf(sep) > 0).map((l) => {
    const i = l.indexOf(sep), v = l.slice(i + 1)
    return [l.slice(0, i).trim(), sep === ':' ? v.trim() : v]
  }))
  // a value of several lines has no place in the text: it stays as it is, and can be taken out
  const several = Object.entries(value ?? {}).filter(([, v]) => v.includes('\n'))
  const single = Object.fromEntries(Object.entries(value ?? {}).filter(([, v]) => !v.includes('\n')))
  // what was typed counts while it says the same as the step: another step can take this place (moved up or down)
  const text = JSON.stringify(parse(typed)) === JSON.stringify(single) ? typed : Object.entries(single).map(([k, v]) => `${k}${sep}${sep === ':' ? ' ' : ''}${v}`).join('\n')
  const lines = text.split('\n').filter((l) => l.trim())
  const bad = lines.filter((l) => l.indexOf(sep) < 1)
  return (
    <Field label={label} hint={hint}>
      <textarea className="mono" rows={Math.max(2, Math.min(8, lines.length + 1))} spellCheck={false} value={text} placeholder={placeholder} onChange={(e) => {
        setText(e.target.value)
        onChange({ ...Object.fromEntries(several), ...parse(e.target.value) })
      }} />
      {several.map(([k]) => (
        <span key={k} className="muted small"><code>{k}</code> has several lines and is kept as it is. <button type="button" className="link" onClick={() => onChange(Object.fromEntries(Object.entries(value ?? {}).filter(([n]) => n !== k)))}>Remove {k}</button></span>
      ))}
      {bad.length > 0 && <span className="warn-text small" role="alert">Not saved, no “{sep}” in it: {bad.join(', ')}</span>}
    </Field>
  )
}

function Expect({ value, fallback, onChange }: { value: HttpOpts['expect']; fallback: string; onChange: (v: HttpOpts['expect']) => void }) {
  const [typed, setText] = useState('')
  const parse = (all: string) => all.split(',').map((c) => c.trim().toLowerCase()).filter(Boolean).map((c) => (/^\d+$/.test(c) ? Number(c) : c))
  const text = JSON.stringify(parse(typed)) === JSON.stringify(value ?? []) ? typed : (value ?? []).join(', ')
  return (
    <Field label="Good answers" hint={`Status codes or classes like 2xx, with commas between. Empty = ${fallback}`}>
      <input className="mono" value={text} placeholder={fallback} onChange={(e) => {
        setText(e.target.value)
        const codes = parse(e.target.value)
        onChange(codes.length ? codes : undefined)
      }} />
    </Field>
  )
}

const Seconds = ({ label, hint, value, fallback, max, onChange }: { label: string; hint?: string; value?: number; fallback: number; max: number; onChange: (v?: number) => void }) => (
  <Field label={label} hint={hint}><input type="number" min={1} max={max} value={value ?? ''} placeholder={String(fallback)} onChange={(e) => onChange(whole(e.target.value))} /></Field>
)

const Verify = ({ value, onChange }: { value?: boolean; onChange: (v?: boolean) => void }) => (
  <label className="check"><input type="checkbox" checked={value !== false} onChange={(e) => onChange(e.target.checked ? undefined : false)} /> check the certificate</label>
)

/** The options of a job step `command`. */
export function CommandFields({ o, params, onChange }: { o: CommandOpts; params: string[]; onChange: (o: CommandOpts) => void }) {
  const set = (patch: Partial<CommandOpts>) => onChange(clean({ ...o, ...patch }))
  return (
    <div className="stack tight">
      <Field label="Commands" hint="bash, as root, on every machine of this step. The first command that fails ends them and fails the step. The output is in the log of the run">
        <textarea className="mono" rows={6} spellCheck={false} value={o.run ?? ''} placeholder={'systemctl stop myapp\nrsync -a /srv/data/ /mnt/nas/data/\nsystemctl start myapp'} onChange={(e) => set({ run: e.target.value })} />
      </Field>
      {params.length > 0 && <p className="muted small">The parameters of this job are variables in it: {params.map((p, i) => <span key={p}>{i > 0 && ', '}<code>"${p}"</code></span>)}. Keep the quotes.</p>}
      <Pairs label="More variables" sep="=" hint={'One per line. A secret goes here, not into the commands: TOKEN=${secret:name}'} value={o.env} placeholder={'TOKEN=${secret:backup/token}'} onChange={(env) => set({ env })} />
      <Seconds label="Time limit (seconds)" hint="Per machine. After it the commands are stopped" value={o.timeout} fallback={300} max={7200} onChange={(timeout) => set({ timeout })} />
    </div>
  )
}

const METHODS = ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'] as const

/** The options of a job step `http`. */
export function HttpFields({ o, onChange }: { o: HttpOpts; onChange: (o: HttpOpts) => void }) {
  const set = (patch: Partial<HttpOpts>) => onChange(clean({ ...o, ...patch }))
  const method = o.method ?? 'GET'
  return (
    <div className="stack tight">
      <Field label="Method"><select value={method} onChange={(e) => set({ method: e.target.value === 'GET' ? undefined : e.target.value as HttpOpts['method'] })}>{METHODS.map((m) => <option key={m}>{m}</option>)}</select></Field>
      <Field label="URL" hint={'Called by Proxer. A parameter works behind the host: /items/${name}. A URL that is a secret: ${secret:name}'}>
        <input className="mono" value={o.url ?? ''} placeholder="https://example.com/hooks/done" onChange={(e) => set({ url: e.target.value.trim() })} />
      </Field>
      <Pairs label="Headers" sep=":" hint={'One per line, also with ${secret:name}'} value={o.headers} placeholder={'Authorization: Bearer ${secret:app/token}'} onChange={(headers) => set({ headers })} />
      {!['GET', 'HEAD'].includes(method) && (
        <Field label="Body" hint={'Text or JSON, with ${name} and ${secret:name}. JSON needs the header Content-Type: application/json'}>
          <textarea className="mono" rows={4} spellCheck={false} value={o.body ?? ''} onChange={(e) => set({ body: e.target.value })} />
        </Field>
      )}
      <div className="row gap wrap">
        <Expect value={o.expect} fallback="2xx" onChange={(expect) => set({ expect })} />
        <Field label="Text in the answer" hint="The step fails without it. Empty = not looked at"><input value={o.contains ?? ''} onChange={(e) => set({ contains: e.target.value })} /></Field>
        <Seconds label="Time limit (seconds)" value={o.timeout} fallback={30} max={300} onChange={(timeout) => set({ timeout })} />
      </div>
      <Verify value={o.verify} onChange={(verify) => set({ verify })} />
    </div>
  )
}

/** The options of a job step `wait`. */
export function WaitFields({ o, vms, onChange }: { o: WaitOpts; vms: MachineRef[]; onChange: (o: WaitOpts) => void }) {
  const [picked, setByUrl] = useState(Boolean(o.url))
  const byUrl = o.url ? true : o.host || o.port ? false : picked
  const set = (patch: Partial<WaitOpts>) => onChange(clean({ ...o, ...patch }))
  return (
    <div className="stack tight">
      <div className="row gap" role="radiogroup" aria-label="What to wait for">
        <label className="check"><input type="radio" checked={!byUrl} onChange={() => { setByUrl(false); set({ url: undefined, expect: undefined, verify: undefined }) }} /> a port that accepts connections</label>
        <label className="check"><input type="radio" checked={byUrl} onChange={() => { setByUrl(true); set({ host: undefined, port: undefined }) }} /> a URL that answers</label>
      </div>
      {byUrl ? <>
        <Field label="URL" hint="Asked by Proxer"><input className="mono" value={o.url ?? ''} placeholder="https://cloud.example.com/status" onChange={(e) => { setByUrl(true); set({ url: e.target.value.trim() }) }} /></Field>
        <Expect value={o.expect} fallback="2xx, 3xx" onChange={(expect) => set({ expect })} />
        <Verify value={o.verify} onChange={(verify) => set({ verify })} />
      </> : (
        <div className="row gap">
          <Field label="Machine or address" hint="A machine by its name, a host name or an address">
            <input className="mono" list="wait-machines" value={o.host ?? ''} placeholder="db01" onChange={(e) => { setByUrl(false); set({ host: e.target.value.trim() }) }} />
            <datalist id="wait-machines">{vms.map((v) => <option key={v.name} value={v.name} />)}</datalist>
          </Field>
          <Field label="Port"><input type="number" min={1} max={65535} value={o.port ?? ''} placeholder="5432" onChange={(e) => set({ port: whole(e.target.value) })} /></Field>
        </div>
      )}
      <div className="row gap">
        <Seconds label="Give up after (seconds)" hint="The step then fails" value={o.timeout} fallback={300} max={7200} onChange={(timeout) => set({ timeout })} />
        <Seconds label="Ask every (seconds)" value={o.interval} fallback={5} max={300} onChange={(interval) => set({ interval })} />
      </div>
    </div>
  )
}
