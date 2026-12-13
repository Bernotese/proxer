import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { Badge, Card, ErrorBox, Field } from '../components/ui'
import type { SecretAudit, SecretIn, SecretKind, SecretMeta } from '../types'

const KINDS: SecretKind[] = ['password', 'token', 'certificate', 'ssh-key', 'text', 'url']
const KIND_LABEL: Record<SecretKind, string> = {
  password: 'Password', token: 'Token', certificate: 'Certificate', 'ssh-key': 'SSH key', text: 'Text', url: 'URL',
}
const FIELD_LABEL: Record<string, string> = { private_key: 'Private key', chain: 'Chain', public_key: 'Public key' }
const REVEAL_SECONDS = 30
const NAME_RE = /^[a-z0-9][a-z0-9._/-]{0,127}$/
const when = (t?: number) => (t ? new Date(t * 1000).toLocaleString() : '—')

type Creator = 'all' | 'user' | 'job' | 'token'
const creatorOf = (by: string): Exclude<Creator, 'all'> | 'other' =>
  by === 'user' ? 'user' : by.startsWith('job') ? 'job' : by.startsWith('token:') ? 'token' : 'other'

export function CreatorBadge({ by }: { by: string }) {
  const c = creatorOf(by)
  if (c === 'job') {
    const id = by.split(':')[1]
    return <span className="badge vault-job" title={`Created by job ${id ?? ''}`}>{id ? <a href={`#/jobs/${id}`}>job {id.slice(0, 6)}</a> : 'job'}</span>
  }
  if (c === 'token') return <span className="badge vault-token" title="Created with an API token">{by.slice(6)}</span>
  return <span className="badge">{by === 'user' ? 'you' : by}</span>
}

function KindBadge({ kind }: { kind: SecretKind }) {
  return <span className={`badge vault-kind vault-kind-${kind}`}>{KIND_LABEL[kind] ?? kind}</span>
}

function expiry(m: SecretMeta): { text: string; tone: 'ok' | 'bad' | 'busy' } | null {
  const end = m.info?.not_after
  if (!end) return null
  const days = Math.floor((end * 1000 - Date.now()) / 86400000)
  if (days < 0) return { text: `expired ${-days} d ago`, tone: 'bad' }
  return { text: `expires in ${days} d`, tone: days < 21 ? 'busy' : 'ok' }
}

export default function Secrets({ selected }: { selected?: string }) {
  const [items, setItems] = useState<SecretMeta[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<'entries' | 'audit'>('entries')
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState<SecretKind | 'all'>('all')
  const [creator, setCreator] = useState<Creator>('all')
  const [editing, setEditing] = useState<SecretMeta | 'new' | null>(null)

  const load = () => api.secrets().then((x) => { setItems(x); setError(null) }).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

  const shown = useMemo(() => (items ?? []).filter((m) =>
    (kind === 'all' || m.kind === kind)
    && (creator === 'all' || creatorOf(m.created_by) === creator)
    && (!query || m.name.includes(query.toLowerCase()) || m.description.toLowerCase().includes(query.toLowerCase())
      || m.tags.some((t) => t.includes(query.toLowerCase())))), [items, kind, creator, query])
  const current = items?.find((m) => m.name === selected) ?? null
  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const m of items ?? []) c[m.kind] = (c[m.kind] ?? 0) + 1
    return c
  }, [items])

  const saved = (m: SecretMeta) => { setEditing(null); load(); go(`/secrets/${m.name}`) }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Secrets</h1>
          <p className="muted">Passwords, tokens, certificates and keys, encrypted in <code>.proxer/vault.enc</code>. Jobs create their own with <code>{"{{ secret('name', generate=True) }}"}</code>; modules reference one as <code>vault:name</code>.</p>
        </div>
        <button className="primary" onClick={() => { setTab('entries'); setEditing('new') }}>+ New secret</button>
      </header>
      <ErrorBox error={error} />
      <div className="tabs">
        <button className={tab === 'entries' ? 'tab active' : 'tab'} onClick={() => setTab('entries')}>Entries{items ? ` (${items.length})` : ''}</button>
        <button className={tab === 'audit' ? 'tab active' : 'tab'} onClick={() => setTab('audit')}>Audit log</button>
      </div>
      {tab === 'audit' ? <AuditLog /> : (
        <>
          <div className="toolbar">
            <input className="search" placeholder="Filter by name, description, tag" value={query} onChange={(e) => setQuery(e.target.value)} />
            <div className="segmented">
              <button className={kind === 'all' ? 'active' : ''} onClick={() => setKind('all')}>All</button>
              {KINDS.filter((k) => counts[k]).map((k) => (
                <button key={k} className={kind === k ? 'active' : ''} onClick={() => setKind(k)}>{KIND_LABEL[k]} <span className="muted small">{counts[k]}</span></button>
              ))}
            </div>
            <div className="segmented">
              {(['all', 'user', 'job', 'token'] as Creator[]).map((c) => (
                <button key={c} className={creator === c ? 'active' : ''} onClick={() => setCreator(c)}>
                  {{ all: 'Anyone', user: 'By you', job: 'By jobs', token: 'By tokens' }[c]}
                </button>
              ))}
            </div>
          </div>
          <div className="vault-layout">
            <Card>
              {items === null ? <p className="muted">Loading…</p>
                : shown.length === 0 ? <p className="muted empty">{items.length ? 'Nothing matches the filter.' : 'No secrets yet.'}</p>
                  : <SecretTree items={shown} selected={selected} open={!!query || kind !== 'all' || creator !== 'all'} />}
            </Card>
            <div>
              {editing ? (
                <SecretForm key={editing === 'new' ? 'new' : editing.name} initial={editing === 'new' ? null : editing}
                  existing={new Set((items ?? []).map((m) => m.name))} onSaved={saved} onCancel={() => setEditing(null)} />
              ) : current ? (
                <SecretDetail key={`${current.name}-${current.version}-${current.updated}`} meta={current}
                  onEdit={() => setEditing(current)}
                  onDeleted={() => { go('/secrets'); load() }} />
              ) : (
                <Card><p className="muted">Select a secret to see its details, or create a new one.</p></Card>
              )}
            </div>
          </div>
        </>
      )}
    </>
  )
}

type Node = { dirs: Map<string, Node>; leaves: SecretMeta[]; count: number }

function buildTree(items: SecretMeta[]): Node {
  const root: Node = { dirs: new Map(), leaves: [], count: 0 }
  for (const m of items) {
    const parts = m.name.split('/')
    let n = root
    n.count++
    for (const p of parts.slice(0, -1)) {
      if (!n.dirs.has(p)) n.dirs.set(p, { dirs: new Map(), leaves: [], count: 0 })
      n = n.dirs.get(p) as Node
      n.count++
    }
    n.leaves.push(m)
  }
  return root
}

function SecretTree({ items, selected, open }: { items: SecretMeta[]; selected?: string; open: boolean }) {
  const tree = useMemo(() => buildTree(items), [items])
  return <div className="vault-tree"><TreeLevel node={tree} prefix="" selected={selected} open={open} depth={0} /></div>
}

function TreeLevel({ node, prefix, selected, open, depth }: { node: Node; prefix: string; selected?: string; open: boolean; depth: number }) {
  return (
    <>
      {[...node.dirs.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([name, child]) => (
        <TreeDir key={name} name={name} node={child} prefix={`${prefix}${name}/`} selected={selected}
          open={open || !!selected?.startsWith(`${prefix}${name}/`)} depth={depth} />
      ))}
      {node.leaves.map((m) => {
        const exp = expiry(m)
        return (
          <a key={m.name} href={`#/secrets/${m.name}`} className={`vault-leaf${selected === m.name ? ' active' : ''}`} style={{ paddingLeft: 10 + depth * 16 }}>
            <span className="grow ellipsis mono">{m.name.slice(prefix.length)}</span>
            {exp && exp.tone !== 'ok' && <Badge tone={exp.tone}>{exp.text}</Badge>}
            <KindBadge kind={m.kind} />
            <CreatorBadge by={m.created_by} />
          </a>
        )
      })}
    </>
  )
}

function TreeDir({ name, node, prefix, selected, open, depth }: { name: string; node: Node; prefix: string; selected?: string; open: boolean; depth: number }) {
  const [toggled, setToggled] = useState<boolean | null>(null)  // null: follow the filter / selection
  const expanded = toggled ?? (open || depth === 0)
  const setExpanded = (v: boolean) => setToggled(v)
  return (
    <>
      <button className="vault-dir" style={{ paddingLeft: 10 + depth * 16 }} onClick={() => setExpanded(!expanded)}>
        <span className="vault-caret">{expanded ? '▾' : '▸'}</span>
        <span className="grow mono">{name}/</span>
        <span className="muted small">{node.count}</span>
      </button>
      {expanded && <TreeLevel node={node} prefix={prefix} selected={selected} open={open} depth={depth + 1} />}
    </>
  )
}

/** A hidden value: "Show" reveals it for REVEAL_SECONDS, "Copy" copies it without showing it. */
function SecretValueRow({ label, reveal, multiline }: { label: string; reveal: () => Promise<string>; multiline?: boolean }) {
  const [value, setValue] = useState<string | null>(null)
  const [left, setLeft] = useState(0)
  const [note, setNote] = useState<string | null>(null)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearInterval(timer.current), [])

  const show = async () => {
    if (value !== null) { setValue(null); window.clearInterval(timer.current); return }
    try {
      setValue(await reveal())
      setLeft(REVEAL_SECONDS)
      window.clearInterval(timer.current)
      timer.current = window.setInterval(() => setLeft((s) => {
        if (s <= 1) { window.clearInterval(timer.current); setValue(null); return 0 }
        return s - 1
      }), 1000)
    } catch (e) { setNote((e as Error).message) }
  }
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value ?? await reveal())
      setNote('Copied')
      window.setTimeout(() => setNote(null), 2000)
    } catch (e) { setNote((e as Error).message || 'Copy failed') }
  }
  return (
    <div className="vault-value">
      <div className="row between center">
        <span className="field-label">{label}</span>
        <div className="row gap center">
          {note && <span className="muted small">{note}</span>}
          {value !== null && <span className="muted small">hides in {left} s</span>}
          <button onClick={show}>{value !== null ? 'Hide' : 'Show'}</button>
          <button onClick={copy}>Copy</button>
        </div>
      </div>
      {value === null ? <div className="vault-mask mono">••••••••••••</div>
        : multiline || value.includes('\n') ? <pre className="code vault-plain">{value}</pre>
          : <div className="vault-plain mono">{value}</div>}
    </div>
  )
}

function SecretDetail({ meta, onEdit, onDeleted }: { meta: SecretMeta; onEdit: () => void; onDeleted: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const [audit, setAudit] = useState<SecretAudit[]>([])
  useEffect(() => { api.secretsAudit(meta.name).then((a) => setAudit(a.filter((r) => r.name === meta.name).slice(0, 8))).catch(() => {}) }, [meta.name])
  // One reveal per click (each one is audited); the value is not kept after the timer.
  const reveal = async (field?: string) => {
    const r = await api.revealSecret(meta.name)
    return field ? r.fields[field] ?? '' : r.value
  }
  const del = async () => {
    if (!window.confirm(`Delete the secret "${meta.name}"? Modules that use it will fail until it exists again.`)) return
    try { await api.deleteSecret(meta.name); onDeleted() } catch (e) { setError((e as Error).message) }
  }
  const exp = expiry(meta)
  const input = meta.name.match(/^inputs\/([^/]+)\/(.+)$/)
  const secretFields = meta.fields.filter((f) => f !== 'public_key')
  return (
    <Card title={meta.name} actions={<div className="row gap"><button onClick={onEdit}>Edit</button><button className="danger" onClick={del}>Delete</button></div>}>
      <ErrorBox error={error} />
      <div className="stack tight">
        <div className="chips">
          <KindBadge kind={meta.kind} />
          <CreatorBadge by={meta.created_by} />
          <span className="badge">v{meta.version}</span>
          {exp && <Badge tone={exp.tone}>{exp.text}</Badge>}
          {meta.tags.map((t) => <span key={t} className="chip tag">{t}</span>)}
        </div>
        {meta.description && <p className="vault-desc">{meta.description}</p>}
        {input && (
          <p className="muted small">
            Secret module input of {input[1] === '_baseline' ? <a href="#/modules">the baseline</a> : <>machine <a href={`#/vms/${input[1]}`}>{input[1]}</a></>}.
          </p>
        )}
        <SecretValueRow label={meta.kind === 'certificate' ? 'Certificate' : meta.kind === 'ssh-key' ? 'Private key' : 'Value'}
          reveal={() => reveal()} multiline={meta.kind === 'certificate' || meta.kind === 'ssh-key'} />
        {secretFields.map((f) => <SecretValueRow key={f} label={FIELD_LABEL[f] ?? f} reveal={() => reveal(f)} multiline={f !== 'user'} />)}
        {meta.info?.public_key && (
          <div className="vault-value">
            <div className="row between center">
              <span className="field-label">Public key</span>
              <button onClick={() => navigator.clipboard.writeText(meta.info.public_key ?? '')}>Copy</button>
            </div>
            <code className="break small">{meta.info.public_key}</code>
          </div>
        )}
        {meta.info?.subject && (
          <dl className="vault-meta">
            <dt>Subject</dt><dd className="mono">{meta.info.subject}</dd>
            <dt>Issuer</dt><dd className="mono">{meta.info.issuer}</dd>
            {meta.info.dns_names?.length ? <><dt>Names</dt><dd className="mono">{meta.info.dns_names.join(', ')}</dd></> : null}
            <dt>Valid</dt><dd>{when(meta.info.not_before)} – {when(meta.info.not_after)}</dd>
          </dl>
        )}
        <dl className="vault-meta">
          <dt>Created</dt><dd>{when(meta.created)} by <CreatorBadge by={meta.created_by} /></dd>
          <dt>Changed</dt><dd>{when(meta.updated)} by <CreatorBadge by={meta.updated_by} /></dd>
          <dt>In a module</dt><dd><code>{`{{ secret('${meta.name}') }}`}</code> or input <code>vault:{meta.name}</code></dd>
        </dl>
        {audit.length > 0 && (
          <>
            <span className="field-label">Recent activity</span>
            <table className="table small">
              <tbody>{audit.map((a, i) => <tr key={i}><td>{when(a.t)}</td><td>{a.action}</td><td><CreatorBadge by={a.actor} /></td></tr>)}</tbody>
            </table>
          </>
        )}
      </div>
    </Card>
  )
}

function Generator({ onValue, kind }: { onValue: (v: string, fields?: Record<string, string>) => void; kind: SecretKind }) {
  const [length, setLength] = useState(32)
  const [charset, setCharset] = useState('alnum')
  const [error, setError] = useState<string | null>(null)
  const run = async () => {
    try {
      const r = await api.generateSecret(length, charset, kind)
      onValue(r.value, r.fields)
      setError(null)
    } catch (e) { setError((e as Error).message) }
  }
  if (kind === 'ssh-key') return <div className="row gap center"><button onClick={run}>Generate ed25519 key pair</button>{error && <span className="bad-text small">{error}</span>}</div>
  return (
    <div className="vault-gen">
      <div className="row gap center">
        <span className="muted small">Length</span>
        <input type="range" min={8} max={128} value={length} onChange={(e) => setLength(Number(e.target.value))} />
        <input className="num" type="number" min={8} max={256} value={length} onChange={(e) => setLength(Number(e.target.value))} />
      </div>
      <div className="row gap center">
        <div className="segmented">
          {[['alnum', 'A-z 0-9'], ['symbols', '+ symbols'], ['hex', 'hex']].map(([c, l]) => (
            <button key={c} className={charset === c ? 'active' : ''} onClick={() => setCharset(c)}>{l}</button>
          ))}
        </div>
        <button onClick={run}>Generate</button>
        {error && <span className="bad-text small">{error}</span>}
      </div>
    </div>
  )
}

function SecretForm({ initial, existing, onSaved, onCancel }: {
  initial: SecretMeta | null; existing: Set<string>; onSaved: (m: SecretMeta) => void; onCancel: () => void
}) {
  const [name, setName] = useState(initial?.name ?? '')
  const [kind, setKind] = useState<SecretKind>(initial?.kind ?? 'password')
  const [value, setValue] = useState('')
  const [fields, setFields] = useState<Record<string, string>>({})
  const [description, setDescription] = useState(initial?.description ?? '')
  const [tags, setTags] = useState((initial?.tags ?? []).join(', '))
  const [showValue, setShowValue] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const edit = initial !== null

  const nameError = !edit && name && (!NAME_RE.test(name) || name.includes('//') || name.endsWith('/'))
    ? 'Lowercase letters, digits and . _ / - ; "/" makes folders.'
    : !edit && existing.has(name) ? 'A secret with this name exists.' : null
  const multiline = kind === 'certificate' || kind === 'ssh-key' || kind === 'text'
  const setField = (k: string, v: string) => setFields((f) => ({ ...f, [k]: v }))

  const save = async () => {
    setBusy(true)
    setError(null)
    const cleanFields = Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== ''))
    const body: SecretIn = {
      kind, description, tags: tags.split(',').map((t) => t.trim()).filter(Boolean),
      value: value === '' ? null : value,
      fields: Object.keys(cleanFields).length ? cleanFields : null,  // merged with the stored fields
    }
    try {
      if (!edit && body.value === null) throw new Error('Enter a value or generate one.')
      onSaved(edit ? await api.saveSecret(name, body) : await api.createSecret({ ...body, name }))
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  return (
    <Card title={edit ? `Edit ${initial.name}` : 'New secret'}>
      <div className="form">
        <ErrorBox error={error} />
        <Field label="Name" hint={nameError ?? 'For example db/main, certs/example.org, api/hetzner. "/" groups entries into folders.'}>
          <input className="mono" value={name} readOnly={edit} autoFocus={!edit} placeholder="db/main" onChange={(e) => setName(e.target.value.toLowerCase())} />
        </Field>
        <Field label="Kind">
          <select value={kind} onChange={(e) => setKind(e.target.value as SecretKind)}>
            {KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
        </Field>
        <Field label={kind === 'certificate' ? 'Certificate (PEM)' : kind === 'ssh-key' ? 'Private key' : 'Value'}
          hint={edit ? 'Leave empty to keep the stored value.' : undefined}>
          {multiline
            ? <textarea className="mono" rows={kind === 'text' ? 4 : 8} value={value} spellCheck={false} placeholder={kind === 'certificate' ? '-----BEGIN CERTIFICATE-----' : ''} onChange={(e) => setValue(e.target.value)} />
            : (
              <div className="row gap">
                <input className="mono" type={showValue ? 'text' : 'password'} value={value} autoComplete="new-password" spellCheck={false}
                  placeholder={edit ? '•••••••• (set)' : ''} onChange={(e) => setValue(e.target.value)} />
                <button onClick={() => setShowValue(!showValue)}>{showValue ? 'Hide' : 'Show'}</button>
              </div>
            )}
        </Field>
        {(kind === 'password' || kind === 'token' || kind === 'ssh-key') && (
          <Generator kind={kind} onValue={(v, f) => { setValue(v); setShowValue(true); if (f) setFields((x) => ({ ...x, ...f })) }} />
        )}
        {kind === 'certificate' && (
          <>
            <Field label="Private key (PEM)" hint={edit && initial.fields.includes('private_key') ? 'Stored. Leave empty to keep it.' : undefined}>
              <textarea className="mono" rows={6} spellCheck={false} value={fields.private_key ?? ''} placeholder="-----BEGIN PRIVATE KEY-----" onChange={(e) => setField('private_key', e.target.value)} />
            </Field>
            <Field label="Chain (PEM, optional)" hint={edit && initial.fields.includes('chain') ? 'Stored. Leave empty to keep it.' : 'Intermediate certificates.'}>
              <textarea className="mono" rows={4} spellCheck={false} value={fields.chain ?? ''} onChange={(e) => setField('chain', e.target.value)} />
            </Field>
          </>
        )}
        {kind === 'ssh-key' && (
          <Field label="Public key">
            <input className="mono" value={fields.public_key ?? ''} placeholder={initial?.info?.public_key ?? 'ssh-ed25519 AAAA…'} onChange={(e) => setField('public_key', e.target.value)} />
          </Field>
        )}
        <Field label="Description"><input value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        <Field label="Tags" hint="Comma separated."><input value={tags} onChange={(e) => setTags(e.target.value)} /></Field>
        <div className="row gap">
          <button className="primary" disabled={busy || !!nameError || !name} onClick={save}>{edit ? 'Save' : 'Create'}</button>
          <button onClick={onCancel}>Cancel</button>
        </div>
      </div>
    </Card>
  )
}

function AuditLog() {
  const [rows, setRows] = useState<SecretAudit[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [action, setAction] = useState('all')
  useEffect(() => { api.secretsAudit().then(setRows).catch((e) => setError(e.message)) }, [])
  const actions = useMemo(() => [...new Set((rows ?? []).map((r) => r.action))].sort(), [rows])
  const shown = (rows ?? []).filter((r) => action === 'all' || r.action === action)
  return (
    <Card title="Audit log" actions={
      <div className="segmented">
        {['all', ...actions].map((a) => <button key={a} className={action === a ? 'active' : ''} onClick={() => setAction(a)}>{a}</button>)}
      </div>
    }>
      <ErrorBox error={error} />
      <p className="muted small">Who created, changed, generated, read (jobs), revealed or deleted which secret. Values are never logged. Stored in <code>.proxer/vault-audit.jsonl</code>.</p>
      {rows === null ? <p className="muted">Loading…</p> : shown.length === 0 ? <p className="muted">Nothing yet.</p> : (
        <table className="table">
          <thead><tr><th>When</th><th>Action</th><th>Secret</th><th>By</th></tr></thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i}>
                <td className="small">{when(r.t)}</td>
                <td><span className={`vault-action vault-action-${r.action}`}>{r.action}</span>{r.value === 'same' && <span className="muted small"> (metadata)</span>}</td>
                <td><a className="mono" href={`#/secrets/${r.name}`}>{r.name}</a></td>
                <td><CreatorBadge by={r.actor} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}
