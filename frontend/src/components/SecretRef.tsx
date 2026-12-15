import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Icon } from './icons'
import { ErrorBox, Field, Modal } from './ui'
import type { SecretEnv, SecretMeta } from '../types'

const NAME_RE = /^[a-z0-9][a-z0-9._/-]{0,127}$/

/** Build a ${secret:...} reference (see engine/modules.py SECRET_REF_RE). */
function secretRef(name: string, opts: { generate?: boolean; length?: number; charset?: string; env?: string; field?: string } = {}) {
  const o: string[] = []
  if (opts.generate) {
    o.push('generate')
    if (opts.length && opts.length !== 32) o.push(`length=${opts.length}`)
    if (opts.charset && opts.charset !== 'alnum') o.push(`charset=${opts.charset}`)
    if (opts.env && opts.env !== 'default') o.push(`env=${opts.env}`)
  }
  return `\${secret:${name}${opts.field ? `#${opts.field}` : ''}${o.length ? `|${o.join(',')}` : ''}}`
}

/**
 * A key button next to an input: pick an existing secret or name a new one that the job generates,
 * and insert the reference. ``multiline``: the reference goes on a new line, optionally as KEY=… .
 * ``plain``: pick an existing secret only and hand back its bare name (a field that holds a secret's name,
 * like the credentials of a connection).
 */
export function SecretRefButton({ onInsert, multiline, plain }: { onInsert: (ref: string) => void; multiline?: boolean; plain?: boolean }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" className="icon-btn ref-btn" title="Use a secret from the secret store" aria-label="Use a secret" onClick={() => setOpen(true)}>
        <Icon name="key" size={14} />
      </button>
      {open && <SecretRefPicker multiline={multiline} plain={plain} onClose={() => setOpen(false)} onPick={(r) => { onInsert(r); setOpen(false) }} />}
    </>
  )
}

function SecretRefPicker({ onPick, onClose, multiline, plain }: { onPick: (ref: string) => void; onClose: () => void; multiline?: boolean; plain?: boolean }) {
  const [items, setItems] = useState<SecretMeta[]>([])
  const [envs, setEnvs] = useState<SecretEnv[]>([])
  const [error, setError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [name, setName] = useState('')
  const [generate, setGenerate] = useState(true)
  const [length, setLength] = useState(32)
  const [charset, setCharset] = useState('alnum')
  const [env, setEnv] = useState('default')
  const [variable, setVariable] = useState('')
  useEffect(() => {
    api.secrets().then(setItems).catch((e) => setError(e.message))
    api.secretEnvs().then((e) => setEnvs(e.filter((x) => x.jobs))).catch(() => {})
  }, [])
  const envOf = useMemo(() => Object.fromEntries(envs.map((e) => [e.id, e])), [envs])
  const shown = items.filter((m) => envOf[m.env] && (!query || m.name.includes(query.toLowerCase()))).slice(0, 60)
  const exists = items.some((m) => m.name === name)
  const wrap = (ref: string) => (multiline && variable ? `${variable}=${ref}` : ref)
  const valid = NAME_RE.test(name) && !name.endsWith('/') && !name.includes('//')

  return (
    <Modal title="Use a secret" onClose={onClose}>
      <div className="form">
        <ErrorBox error={error} />
        {multiline && (
          <Field label="As variable (optional)" hint="Inserts a new line KEY=${secret:…}, e.g. for a container's environment.">
            <input className="mono" value={variable} placeholder="MARIADB_ROOT_PASSWORD" onChange={(e) => setVariable(e.target.value.replace(/[^A-Za-z0-9_]/g, ''))} />
          </Field>
        )}
        <div className={plain ? undefined : 'ref-columns'}>
          <div>
            <span className="field-label">An existing secret</span>
            <input className="search" placeholder="Filter" value={query} onChange={(e) => setQuery(e.target.value)} />
            <div className="ref-list">
              {shown.length === 0 && <p className="muted small">No secret here that jobs may use.</p>}
              {shown.map((m) => (
                <button key={m.name} type="button" className="ref-item" onClick={() => onPick(plain ? m.name : wrap(secretRef(m.name)))}>
                  <span className={`env-dot env-${envOf[m.env]?.color ?? 'gray'}`} /><span className="mono grow ellipsis">{m.name}</span>
                  <span className="muted small">{m.kind}</span>
                </button>
              ))}
            </div>
          </div>
          {plain ? <p className="muted small">Not there yet? <a href="#/secrets">Create it under Secrets</a>, in an environment that jobs may use.</p> : <div>
            <span className="field-label">Or a new one the job creates</span>
            <div className="form">
              <Field label="Name" hint={exists ? 'Exists: the job uses it as it is.' : name && !valid ? 'Lowercase letters, digits and . _ / -' : 'For example apps/mariadb-root'}>
                <input className="mono" value={name} placeholder="apps/mariadb-root" onChange={(e) => setName(e.target.value.toLowerCase())} />
              </Field>
              <label className="check"><input type="checkbox" checked={generate} onChange={(e) => setGenerate(e.target.checked)} /> Generate it when it does not exist</label>
              {generate && (
                <div className="row gap">
                  <Field label="Length"><input className="num" type="number" min={8} max={256} value={length} onChange={(e) => setLength(Number(e.target.value))} /></Field>
                  <Field label="Characters">
                    <select value={charset} onChange={(e) => setCharset(e.target.value)}>
                      <option value="alnum">A-z 0-9</option><option value="symbols">+ symbols</option><option value="hex">hex</option>
                    </select>
                  </Field>
                  <Field label="Environment">
                    <select value={env} onChange={(e) => setEnv(e.target.value)}>
                      {envs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
                    </select>
                  </Field>
                </div>
              )}
              <code className="small break">{wrap(secretRef(name || 'name', { generate, length, charset, env }))}</code>
              <button className="primary" type="button" disabled={!valid} onClick={() => onPick(wrap(secretRef(name, { generate, length, charset, env })))}>Insert</button>
            </div>
          </div>}
        </div>
      </div>
    </Modal>
  )
}
