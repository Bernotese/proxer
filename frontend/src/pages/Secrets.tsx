import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { ask } from '../components/Confirm'
import { seen } from '../answers'
import { api } from '../api'
import { go } from '../router'
import { Badge, Card, ErrorBox, Field, Modal } from '../components/ui'
import { AgentsMayRead, OnePasswordCard } from '../components/OnePassword'
import { SecretApprovals } from '../components/SecretApprovals'
import { CopyCode } from '../components/CopyCode'
import DocsLink from '../components/DocsLink'
import { Icon } from '../components/icons'
import { machineHref } from '../machines'
import { useMe } from '../me'
import { useOnePassword } from '../onepassword'
import type { EnvGrant, EnvLevel, EnvSubjects, OnePasswordStatus, SecretAudit, SecretEnv, SecretIn, SecretKind, SecretMeta, SecretUse } from '../types'
import { stampOf } from '../time'

const KINDS: SecretKind[] = ['password', 'token', 'certificate', 'ssh-key', 'text', 'url']
const KIND_LABEL: Record<SecretKind, string> = {
  password: 'Password', token: 'Token', certificate: 'Certificate', 'ssh-key': 'SSH key', text: 'Text', url: 'URL',
}
const FIELD_LABEL: Record<string, string> = { private_key: 'Private key', chain: 'Chain', public_key: 'Public key' }
const REVEAL_SECONDS = 30
const NAME_RE = /^[a-z0-9][a-z0-9._/-]{0,127}$/
const when = (t?: number) => stampOf(t)

const ENV_COLORS = ['blue', 'teal', 'green', 'amber', 'coral', 'red', 'pink', 'purple', 'gray'] as const
const LEVEL_TEXT: Record<EnvLevel, string> = { none: 'no access', list: 'sees names', read: 'reads values', write: 'reads and writes' }

type Creator = 'all' | 'user' | 'job' | 'token'
const creatorOf = (by: string): Exclude<Creator, 'all'> | 'other' =>
  by === 'user' || by.startsWith('user:') ? 'user' : by.startsWith('job') ? 'job' : by.startsWith('token:') ? 'token' : 'other'

function CreatorBadge({ by }: { by: string }) {
  const me = useMe()
  const c = creatorOf(by)
  if (c === 'job') {
    const id = by.split(':')[1]
    return <span className="badge vault-job" title={`By job ${id ?? ''}`}>{id ? <a href={`#/jobs/${id}`}>job {id.slice(0, 6)}</a> : 'job'}</span>
  }
  if (c === 'token') return <span className="badge vault-token" title="With an API token">{by.slice(6)}</span>
  const user = by === 'user' ? 'admin' : by.startsWith('user:') ? by.slice(5) : by
  return <span className="badge" title={c === 'user' ? `User ${user}` : by}>{c === 'user' && me?.kind === 'user' && me.name === user ? 'you' : user}</span>
}

function EnvChip({ env, id }: { env?: SecretEnv; id: string }) {
  return <span className={`chip env-chip env-${env?.color ?? 'gray'}`} title={env?.description}><span className="env-dot" />{env?.name ?? id}</span>
}

/** "Admins only", "3 grants", ... for an environment card. */
function accessSummary(e: SecretEnv): string {
  if (!e.access) return LEVEL_TEXT[e.level]  // not an admin: only your own level is known
  if (e.access.length === 0) return 'admins only'
  return e.access.map((g) => g.subject.replace(/^role:/, 'all ').replace(/^user:|^token:/, '')).join(', ')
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
  const me = useMe()
  const [items, setItems] = useState(() => seen<SecretMeta[]>('/api/secrets'))
  const [envs, setEnvs] = useState(() => seen<SecretEnv[]>('/api/secret-envs') ?? [])
  // an editor starts from what is stored now, never from the last answer
  const [fresh, setFresh] = useState({ items: false, envs: false })
  const [envError, setEnvError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<'entries' | 'approvals' | 'audit' | 'store'>('entries')
  const [open, setOpen] = useState(0)
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState<SecretKind | 'all'>('all')
  const [creator, setCreator] = useState<Creator>('all')
  const [env, setEnv] = useState<string>('all')
  const [editing, setEditing] = useState<SecretMeta | 'new' | null>(null)
  const [envEditing, setEnvEditing] = useState<SecretEnv | 'new' | null>(null)
  const [store, setStore] = useOnePassword()
  const two = store?.mode === 'two' ? store : null
  const [agents, setAgents] = useState(false)

  const load = () => {
    api.secrets().then((x) => { setItems(x); setError(null); setFresh((f) => ({ ...f, items: true })) }).catch((e) => setError(e.message))
    api.secretApprovals().then((x) => setOpen(x.filter((a) => a.state !== 'approved').length)).catch(() => {})  // the tab itself says why
    api.secretEnvs().then((x) => { setEnvs(x); setEnvError(null); setFresh((f) => ({ ...f, envs: true })) }).catch((e) => setEnvError(e.message))
  }
  const looked = store?.on ? store.last_sync : null  // what the last look brought along
  useEffect(() => { load() }, [looked])
  const [opened, setOpened] = useState(selected)
  if (opened !== selected) { setOpened(selected); if (selected) setTab('entries') }  // a link to a secret, from any tab
  const envById = useMemo(() => Object.fromEntries(envs.map((e) => [e.id, e])), [envs])
  const writable = envs.filter((e) => e.level === 'write')

  const shown = useMemo(() => (items ?? []).filter((m) =>
    (env === 'all' || m.env === env)
    && (kind === 'all' || m.kind === kind)
    && (!agents || m.shared)
    && (creator === 'all' || creatorOf(m.created_by) === creator)
    && (!query || m.name.includes(query.toLowerCase()) || m.description.toLowerCase().includes(query.toLowerCase())
      || m.tags.some((t) => t.includes(query.toLowerCase())))), [items, env, kind, creator, query, agents])
  const current = items?.find((m) => m.name === selected) ?? null
  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const m of items ?? []) if (env === 'all' || m.env === env) c[m.kind] = (c[m.kind] ?? 0) + 1
    return c
  }, [items, env])
  const creators = new Set((items ?? []).map((m) => creatorOf(m.created_by)))
  const expiring = (items ?? []).filter((m) => { const x = expiry(m); return x && x.tone !== 'ok' }).length

  const saved = (m: SecretMeta) => { setEditing(null); load(); go(`/secrets/${m.name}`) }
  // the cards of the environments are a choice only once somebody made one of their own
  const [showEnvs, setShowEnvs] = useState(false)
  const envStrip = showEnvs || env !== 'all' || !!envError || envs.length === 0 || envs.some((e) => !e.system)

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Secrets</h1>
          <p className="muted">{store?.on ? `Kept in 1Password, in the vault${two ? 's' : ''} ${[store.vault, store.shared].map((v) => v?.title).filter(Boolean).join(' and ')}.` : 'Stored encrypted.'} An environment says who may use them. <DocsLink to="secrets" /></p>
        </div>
        <div className="row gap">
          {me?.admin && <button onClick={() => setEnvEditing('new')}><Icon name="plus" />Environment</button>}
          {writable.length > 0 && <button className="primary" onClick={() => { setTab('entries'); setEditing('new') }}><Icon name="plus" />New secret</button>}
        </div>
      </header>
      <ErrorBox error={error} />
      {envError && (
        <div className="error" role="alert">
          <Icon name="alert" /><span className="grow">The environments could not be loaded, so access rights are unknown and nothing can be created: {envError}</span>
          <button onClick={load}>Reload</button>
        </div>
      )}
      {!envStrip && <p className="muted small">Only the built-in environments exist, so there is nothing to choose between. <button type="button" className="link small" onClick={() => setShowEnvs(true)}>Show the environments</button></p>}
      {envStrip && <div className="env-strip" role="group" aria-label="Environments">
        <button aria-pressed={env === 'all'} className={`env-card env-all${env === 'all' ? ' active' : ''}`} onClick={() => setEnv('all')}>
          <span className="env-card-name">All environments</span>
          <span className="env-card-count">{items?.length ?? '…'}</span>
          <span className="env-card-meta">{envError ? 'environments not loaded' : `${envs.length} environment${envs.length === 1 ? '' : 's'}`}{expiring ? ` · ${expiring} expiring` : ''}</span>
        </button>
        {envs.map((e) => (
          <div key={e.id} className={`env-card env-${e.color}${env === e.id ? ' active' : ''}`}>
            <button className="env-card-hit" onClick={() => setEnv(env === e.id ? 'all' : e.id)} aria-pressed={env === e.id}>
              <span className="env-card-name"><span className="env-dot" />{e.name}</span>
              <span className="env-card-count">{e.count}</span>
              <span className="env-card-meta" title={e.description}>
                <Icon name={e.access && e.access.length === 0 ? 'lock' : 'users'} size={12} />{accessSummary(e)}
              </span>
              <span className="env-card-meta">{e.jobs ? <><Icon name="jobs" size={12} />jobs may use</> : <><Icon name="lock" size={12} />not for jobs</>}</span>
            </button>
            {me?.admin && <button className="icon-btn env-card-edit" aria-label={`Edit ${e.name}`} title="Access and settings" disabled={!fresh.envs} onClick={() => setEnvEditing(e)}><Icon name="edit" size={14} /></button>}
          </div>
        ))}
      </div>}
      <div className="tabs">
        <button className={tab === 'entries' ? 'tab active' : 'tab'} onClick={() => setTab('entries')}>Entries{items ? ` (${shown.length})` : ''}</button>
        <button className={tab === 'approvals' ? 'tab active' : 'tab'} onClick={() => setTab('approvals')}>Approvals{open > 0 && <> <Badge tone="bad" title="Uses of secrets that need a decision">{open}</Badge></>}</button>
        <button className={tab === 'audit' ? 'tab active' : 'tab'} onClick={() => setTab('audit')}>Access log</button>
        {store && <button className={tab === 'store' ? 'tab active' : 'tab'} onClick={() => setTab('store')}>1Password{store.on && (store.last_error || !!store.missing?.length || !!store.failed?.length) && <> <Badge tone="bad" title="Needs a look">!</Badge></>}</button>}
      </div>
      {tab === 'store' && store ? <OnePasswordCard status={store} onStatus={(s) => { setStore(s); load() }} /> : tab === 'audit' ? <AuditLog /> : tab === 'approvals' ? <SecretApprovals onOpen={setOpen} /> : (
        <>
          <div className="toolbar">
            <input className="search" aria-label="Filter the secrets" placeholder="Filter by name, description, tag" value={query} onChange={(e) => setQuery(e.target.value)} />
            {(Object.keys(counts).length > 1 || kind !== 'all') && <div className="segmented">
              <button className={kind === 'all' ? 'active' : ''} onClick={() => setKind('all')}>All</button>
              {KINDS.filter((k) => counts[k]).map((k) => (
                <button key={k} className={kind === k ? 'active' : ''} onClick={() => setKind(k)}>{KIND_LABEL[k]} <span className="muted small">{counts[k]}</span></button>
              ))}
            </div>}
            {(creators.size > 1 || creator !== 'all') && <div className="segmented">
              {(['all', 'user', 'job', 'token'] as Creator[]).map((c) => (
                <button key={c} className={creator === c ? 'active' : ''} onClick={() => setCreator(c)}>
                  {{ all: 'Anyone', user: 'By people', job: 'By jobs', token: 'By tokens' }[c]}
                </button>
              ))}
            </div>}
            {items?.some((m) => m.shared) && <label className="check"><input type="checkbox" checked={agents} onChange={(e) => setAgents(e.target.checked)} /> Only those agents may read</label>}
          </div>
          <div className="vault-layout">
            <Card>
              {items === null ? <p className="muted">Loading…</p>
                : shown.length === 0 ? <p className="muted empty">{items.length ? 'Nothing matches the filter.' : envs.length ? 'No secrets you may see yet.' : 'No secrets yet.'}</p>
                  : <SecretTree items={shown} selected={selected} open={!!query || agents || kind !== 'all' || creator !== 'all' || env !== 'all'} envs={envById} />}
            </Card>
            <div>
              {editing ? (
                <SecretForm key={editing === 'new' ? 'new' : editing.name} initial={editing === 'new' ? null : editing}
                  envs={writable} sharing={two?.sharing ?? null} defaultEnv={env !== 'all' && envById[env]?.level === 'write' ? env : writable[0]?.id ?? 'default'}
                  existing={new Set((items ?? []).map((m) => m.name))} onSaved={saved} onCancel={() => setEditing(null)} />
              ) : current ? (
                <SecretDetail key={`${current.name}-${current.version}-${current.updated}-${current.env}`} meta={current} env={envById[current.env]} sharing={two?.sharing ?? null} onShared={(s) => { setStore(s); load() }}
                  onEdit={fresh.items && fresh.envs ? () => setEditing(current) : undefined}
                  onDeleted={() => { go('/secrets'); load() }} />
              ) : (
                <Card><UsageHelp /></Card>
              )}
            </div>
          </div>
        </>
      )}
      {envEditing && <EnvEditor two={two} initial={envEditing === 'new' ? null : envEditing} onClose={() => setEnvEditing(null)}
        onSaved={() => { setEnvEditing(null); load() }} />}
    </>
  )
}

/** Shown when no secret is selected: how secrets get into machines and pipelines. */
function UsageHelp() {
  return (
    <div className="stack tight usage-help">
      <h2>Using secrets</h2>
      <p className="small"><strong>The short way:</strong> type the value into the field of a module. It is kept here, never in git.</p>
      <p className="small"><strong>One value in several places:</strong> create it here and name it in a field with <code>{'${secret:apps/db}'}</code>.</p>
            <p className="small"><strong>A new password:</strong> <code>{'${secret:apps/db|generate}'}</code> makes one on the first run and keeps it. <DocsLink to="secretReferences" /></p>
    </div>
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

type EnvMap = Record<string, SecretEnv>

function SecretTree({ items, selected, open, envs }: { items: SecretMeta[]; selected?: string; open: boolean; envs: EnvMap }) {
  const tree = useMemo(() => buildTree(items), [items])
  return <div className="vault-tree"><TreeLevel node={tree} prefix="" selected={selected} open={open} depth={0} envs={envs} /></div>
}

function TreeLevel({ node, prefix, selected, open, depth, envs }: { node: Node; prefix: string; selected?: string; open: boolean; depth: number; envs: EnvMap }) {
  return (
    <>
      {[...node.dirs.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([name, child]) => (
        <TreeDir key={name} name={name} node={child} prefix={`${prefix}${name}/`} selected={selected}
          open={open || !!selected?.startsWith(`${prefix}${name}/`)} depth={depth} envs={envs} />
      ))}
      {node.leaves.map((m) => {
        const exp = expiry(m)
        return (
          <div key={m.name} className={`vault-leaf${selected === m.name ? ' active' : ''}`} style={{ paddingLeft: 10 + depth * 16 }}>
            {/* the job link of the creator badge is a sibling of the secret's link, never inside it */}
            <a href={`#/secrets/${m.name}`} className="vault-leaf-link" aria-current={selected === m.name ? 'true' : undefined}>
              <span className={`env-dot env-${envs[m.env]?.color ?? 'gray'}`} title={envs[m.env]?.name ?? m.env} />
              <span className="grow ellipsis mono">{m.name.slice(prefix.length)}</span>
              {!!m.used_by?.length && <span className="muted small" title={`Used by ${m.used_by.map((u) => u.id).join(', ')}`}>{m.used_by.length}×</span>}
              {exp && exp.tone !== 'ok' && <Badge tone={exp.tone}>{exp.text}</Badge>}
              {m.shared && <Badge title="Agents may read it">agents</Badge>}
              <KindBadge kind={m.kind} />
            </a>
            <CreatorBadge by={m.created_by} />
          </div>
        )
      })}
    </>
  )
}

function TreeDir({ name, node, prefix, selected, open, depth, envs }: { name: string; node: Node; prefix: string; selected?: string; open: boolean; depth: number; envs: EnvMap }) {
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
      {expanded && <TreeLevel node={node} prefix={prefix} selected={selected} open={open} depth={depth + 1} envs={envs} />}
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

const USE_LINK: Record<SecretUse['kind'], (id: string) => string> = {
  vm: (id) => machineHref(id), host: (id) => machineHref(id, 'host'), baseline: () => '#/modules', job: (id) => `#/jobs/def/${id}`, module: (id) => `#/modules/${id}`,
  integration: (id) => `#/integrations/${id}`, settings: () => '#/notifications', app: (id) => `#/apps/${id}`,
}

function SecretDetail({ meta, env, sharing, onShared, onEdit, onDeleted }: {
  meta: SecretMeta; env?: SecretEnv; sharing: OnePasswordStatus['sharing'] | null; onShared: (s: OnePasswordStatus) => void; onEdit?: () => void; onDeleted: () => void }) {
  const level = meta.access ?? 'write'
  const canRead = level === 'read' || level === 'write'
  const canWrite = level === 'write'
  const [error, setError] = useState<string | null>(null)
  const [audit, setAudit] = useState<SecretAudit[]>([])
  useEffect(() => { api.secretsAudit(meta.name).then((a) => setAudit(a.filter((r) => r.name === meta.name).slice(0, 8))).catch(() => {}) }, [meta.name])
  // The certificate definition that keeps this entry current, if any (Certificates page).
  const [managed, setManaged] = useState<{ secret: string; id: string } | null>(null)
  useEffect(() => {
    if (meta.kind !== 'certificate') return
    api.certificates().then((r) => {
      const c = r.certificates.find((x) => x.secret_name === meta.name)
      setManaged(c ? { secret: meta.name, id: c.id } : null)
    }).catch(() => {})
  }, [meta.name, meta.kind])
  const managedBy = managed?.secret === meta.name ? managed.id : null
  // One reveal per click (each one is audited); the value is not kept after the timer.
  const reveal = async (field?: string) => {
    const r = await api.revealSecret(meta.name)
    return field ? r.fields[field] ?? '' : r.value
  }
  const del = async () => {
    if (!await ask(`Delete the secret "${meta.name}"? Modules that use it will fail until it exists again.`, { action: 'Delete', danger: true, usedBy: (meta.used_by ?? []).map((u) => `${u.kind} ${u.id}`) })) return
    try { await api.deleteSecret(meta.name); onDeleted() } catch (e) { setError((e as Error).message) }
  }
  const exp = expiry(meta)
  const input = meta.name.match(/^inputs\/([^/]+)\/(.+)$/)
  const secretFields = meta.fields.filter((f) => f !== 'public_key')
  return (
    <Card title={meta.name} actions={canWrite ? <div className="row gap"><button disabled={!onEdit} onClick={onEdit}>Edit</button><button className="danger" onClick={del}>Delete</button></div> : <span className="muted small">{LEVEL_TEXT[level]}</span>}>
      <ErrorBox error={error} />
      <div className="stack tight">
        <div className="chips">
          <EnvChip env={env} id={meta.env} />
          <KindBadge kind={meta.kind} />
          <CreatorBadge by={meta.created_by} />
          <span className="badge">v{meta.version}</span>
          {exp && <Badge tone={exp.tone}>{exp.text}</Badge>}
          {meta.tags.map((t) => <span key={t} className="chip tag">{t}</span>)}
        </div>
        {meta.description && <p className="vault-desc">{meta.description}</p>}
        {input && (
          <p className="muted small">
            {input[1].startsWith('_app.') ? <>Secret of the app <a href={`#/apps/${encodeURIComponent(input[1].slice(5))}`}>{input[1].slice(5)}</a></>
              : input[1].startsWith('_job.') ? <>Secret of the job <a href={`#/jobs/def/${encodeURIComponent(input[1].slice(5))}`}>{input[1].slice(5)}</a></>
              : <>Secret module input of {input[1] === '_baseline' ? <a href="#/modules">the baseline</a> : <>machine <a href={machineHref(input[1], meta.used_by?.some((u) => u.kind === 'host' && u.id === input[1]) ? 'host' : 'vm')}>{input[1]}</a></>}</>}.
          </p>
        )}
        {sharing && (input
          ? <AgentsMayRead kind="owner" id={input[1]} on={!!meta.shared} what="all secrets of this machine, app or job" onSaved={onShared} />
          : <AgentsMayRead kind="secret" id={meta.name} on={!!meta.shared} what="this secret" onSaved={onShared} />)}
        {canRead ? (
          <>
            <SecretValueRow label={meta.kind === 'certificate' ? 'Certificate' : meta.kind === 'ssh-key' ? 'Private key' : 'Value'}
              reveal={() => reveal()} multiline={meta.kind === 'certificate' || meta.kind === 'ssh-key'} />
            {secretFields.map((f) => <SecretValueRow key={f} label={FIELD_LABEL[f] ?? f} reveal={() => reveal(f)} multiline={f !== 'user'} />)}
          </>
        ) : <p className="muted small"><Icon name="lock" size={12} /> You may see that this secret exists, not its value.</p>}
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
            {managedBy && <><dt>Renewed by</dt><dd>certificate <a className="text-link" href={`#/certificates/${encodeURIComponent(managedBy)}`}>{managedBy}</a> (Let's Encrypt, automatic)</dd></>}
          </dl>
        )}
        <dl className="vault-meta">
          <dt>Created</dt><dd>{when(meta.created)} by <CreatorBadge by={meta.created_by} /></dd>
          <dt>Changed</dt><dd>{when(meta.updated)} by <CreatorBadge by={meta.updated_by} /></dd>
        </dl>
        <span className="field-label">Use it</span>
        <dl className="vault-meta use-it">
          <dt>Module input, pipeline</dt><dd><CopyCode text={`\${secret:${meta.name}}`} /></dd>
          {secretFields.map((f) => <Fragment key={f}><dt>Field {FIELD_LABEL[f] ?? f}</dt><dd><CopyCode text={`\${secret:${meta.name}#${f}}`} /></dd></Fragment>)}
          <dt>Module template</dt><dd><CopyCode text={`{{ secret('${meta.name}') }}`} /></dd>
          <dt>API (POST)</dt><dd><CopyCode text={`${location.origin}/api/secrets/${meta.name}/reveal`} /></dd>
          {env && !env.jobs && <><dt>Jobs</dt><dd className="warn-text small">Jobs may not use the environment {env.name}: a reference fails until an admin allows it.</dd></>}
        </dl>
        {!!meta.used_by?.length && (
          <>
            <span className="field-label">Used by</span>
            <div className="chips">
              {meta.used_by.map((u) => <a key={`${u.kind}-${u.id}`} className="chip" href={USE_LINK[u.kind](u.id)}>{u.kind} {u.id}{u.generate && <span className="muted small"> · generates</span>}</a>)}
            </div>
          </>
        )}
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

function SecretForm({ initial, existing, envs, defaultEnv, sharing, onSaved, onCancel }: {
  initial: SecretMeta | null; existing: Set<string>; envs: SecretEnv[]; defaultEnv: string; sharing: OnePasswordStatus['sharing'] | null; onSaved: (m: SecretMeta) => void; onCancel: () => void
}) {
  const [envId, setEnvId] = useState(initial?.env ?? defaultEnv)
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
  const [agents, setAgents] = useState<boolean | null>(null)  // null: what the environment says
  const shared = agents ?? !!sharing?.envs[envId]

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
      kind, description, tags: tags.split(',').map((t) => t.trim()).filter(Boolean), env: envId,
      value: value === '' ? null : value,
      fields: Object.keys(cleanFields).length ? cleanFields : null,  // merged with the stored fields
      ...(!edit && sharing && agents !== null ? { shared: agents } : {}),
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
        <div className="row gap">
          <Field label="Kind">
            <select value={kind} onChange={(e) => setKind(e.target.value as SecretKind)}>
              {KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
            </select>
          </Field>
          <Field label="Environment" hint={edit && envId !== initial.env ? 'Saving moves the secret.' : envs.find((e) => e.id === envId)?.description}>
            <select value={envId} onChange={(e) => setEnvId(e.target.value)}>
              {envs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
              {!envs.some((e) => e.id === envId) && <option value={envId}>{envId}</option>}
            </select>
          </Field>
        </div>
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
        {!edit && sharing && <label className="check"><input type="checkbox" checked={shared} onChange={(e) => setAgents(e.target.checked)} /> Agents may read this secret</label>}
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
    <Card title="Access log" actions={
      <div className="segmented">
        {['all', ...actions].map((a) => <button key={a} className={action === a ? 'active' : ''} onClick={() => setAction(a)}>{a}</button>)}
      </div>
    }>
      <ErrorBox error={error} />
      <p className="muted small">Who did what with which secret. Values are never logged.</p>
      {rows === null ? <p className="muted">Loading…</p> : shown.length === 0 ? <p className="muted">Nothing yet.</p> : (
        <table className="table">
          <thead><tr><th>When</th><th>Action</th><th>Secret</th><th>By</th></tr></thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i}>
                <td className="small">{when(r.t)}</td>
                <td><span className={`vault-action vault-action-${r.action}`}>{r.action}</span>{r.value === 'same' && <span className="muted small"> (metadata)</span>}</td>
                <td>{r.name.startsWith('env:') || r.name.startsWith('user:') ? <code>{r.name}</code> : <a className="mono" href={`#/secrets/${r.name}`}>{r.name}</a>}</td>
                <td><CreatorBadge by={r.actor} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

const SUBJECT_LABEL = (s: string) => s.startsWith('role:') ? `every ${s.slice(5)}` : s.startsWith('user:') ? `user ${s.slice(5)}` : `token ${s.slice(6)}`

/** Create or change an environment: name, colour, whether jobs may use it, and who may list, read or write. */
export function EnvEditor({ initial, two, onClose, onSaved }: { two?: OnePasswordStatus | null; initial: SecretEnv | null; onClose: () => void; onSaved: () => void }) {
  const [id, setId] = useState(initial?.id ?? '')
  const [name, setName] = useState(initial?.name ?? '')
  const [description, setDescription] = useState(initial?.description ?? '')
  const [color, setColor] = useState(initial?.color ?? 'blue')
  const [jobs, setJobs] = useState(initial?.jobs ?? true)
  const sharedNow = !!(initial && two?.sharing.envs[initial.id])
  const [agents, setAgents] = useState(sharedNow)
  const [access, setAccess] = useState<EnvGrant[]>(initial?.access ?? [])
  const [subjects, setSubjects] = useState<EnvSubjects | null>(null)
  const [pick, setPick] = useState('')
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.envSubjects().then(setSubjects).catch((e) => setError(e.message)) }, [])
  const options = useMemo(() => !subjects ? [] : [
    ...subjects.roles.map((r) => ({ v: `role:${r}`, l: `every ${r}` })),
    ...subjects.users.map((u) => ({ v: `user:${u.name}`, l: `user ${u.name} (${u.role})` })),
    ...subjects.tokens.map((t) => ({ v: `token:${t.name}`, l: `token ${t.name} (${t.scope})` })),
  ].filter((o) => !access.some((g) => g.subject === o.v)), [subjects, access])
  const idOk = /^[a-z0-9][a-z0-9-]{0,31}$/.test(id)
  const save = async () => {
    setError(null)
    const body = { id, name, description, color, jobs, access }
    try {
      if (initial) await api.saveEnv(initial.id, body)
      else await api.createEnv(body)
      if (two && agents !== sharedNow) await api.shareSecrets('env', id, agents)
      onSaved()
    } catch (e) { setError((e as Error).message) }
  }
  const remove = async () => {
    if (!initial) return
    // what still names it would point at nothing: the question lists it. Without an answer it is asked all the same
    const uses = await api.envUses(initial.id).then((r) => r.uses, () => [])
    const usedBy = uses.map((u) => (u.kind === u.id ? u.kind : `${u.kind === 'vm' ? 'machine' : u.kind} ${u.id}`))
    if (!await ask(`Remove the environment ${initial.name}?${usedBy.length ? ' What still names it cannot generate its secret there any more.' : ''}`, { action: 'Remove', danger: true, usedBy })) return
    try { await api.deleteEnv(initial.id); onSaved() } catch (e) { setError((e as Error).message) }
  }
  return (
    <Modal title={initial ? `Environment ${initial.name}` : 'New environment'} onClose={onClose} className="wide">
      <div className="form">
        <ErrorBox error={error} />
        <div className="row gap">
          <Field label="Name"><input autoFocus value={name} placeholder="AI agents" onChange={(e) => {
            setName(e.target.value)
            if (!initial) setId(e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32))
          }} /></Field>
          <Field label="ID" hint={id && !idOk ? 'Lowercase letters, digits and -.' : 'Used in references: env=…'}>
            <input className="mono" value={id} disabled={!!initial} onChange={(e) => setId(e.target.value.toLowerCase())} />
          </Field>
        </div>
        <Field label="Description"><input value={description} placeholder="What lives here and who uses it" onChange={(e) => setDescription(e.target.value)} /></Field>
        <Field label="Colour">
          <div className="swatches" role="radiogroup" aria-label="Colour">
            {ENV_COLORS.map((c) => <button key={c} type="button" role="radio" aria-checked={color === c} aria-label={c} className={`swatch env-${c}${color === c ? ' active' : ''}`} onClick={() => setColor(c)} />)}
          </div>
        </Field>
        <label className="check"><input type="checkbox" checked={jobs} onChange={(e) => setJobs(e.target.checked)} /> Jobs may use these secrets (module inputs, pipelines, <code>|generate</code>)</label>
        {jobs && <p className="muted small">Everyone who may edit machines, modules or jobs can then learn these secrets through a run, even without read access here.</p>}
        {two && <label className="check"><input type="checkbox" checked={agents} onChange={(e) => setAgents(e.target.checked)} /> Agents may read these secrets</label>}
        {two && agents !== sharedNow && <p className="muted small">Counts for every secret here, also where you chose differently before. Secrets of a machine, an app or a job with a choice of its own keep it.</p>}
        <div>
          <span className="field-label">Access</span>
          <p className="muted small">Admins have full access. <strong>list</strong> sees names, <strong>read</strong> also the values, <strong>write</strong> may also change and delete. <DocsLink to="environments" /></p>
          {access.length === 0 && <p className="small"><Icon name="lock" size={12} /> Only admins.</p>}
          <table className="table small">
            <tbody>
              {access.map((g, i) => (
                <tr key={g.subject}>
                  <td>{SUBJECT_LABEL(g.subject)}</td>
                  <td>
                    <div className="segmented">
                      {(['list', 'read', 'write'] as const).map((l) => (
                        <button key={l} type="button" className={g.level === l ? 'active' : ''}
                          onClick={() => setAccess(access.map((x, j) => (j === i ? { ...x, level: l } : x)))}>{l}</button>
                      ))}
                    </div>
                  </td>
                  <td style={{ textAlign: 'right' }}><button className="icon-btn" aria-label={`Remove ${g.subject}`} onClick={() => setAccess(access.filter((_, j) => j !== i))}><Icon name="x" /></button></td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="row gap" style={{ marginTop: 8 }}>
            <select value={pick} onChange={(e) => setPick(e.target.value)} aria-label="Grant access to">
              <option value="">Grant access to…</option>
              {options.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
            </select>
            <button disabled={!pick} onClick={() => { setAccess([...access, { subject: pick, level: 'read' }]); setPick('') }}>Add</button>
          </div>
        </div>
        <div className="row gap between" style={{ marginTop: 8 }}>
          <span>{initial && !initial.system && <button className="danger" disabled={initial.count > 0} title={initial.count ? 'Move or delete its secrets first' : undefined} onClick={remove}>Remove environment</button>}</span>
          <span className="row gap">
            <button onClick={onClose}>Cancel</button>
            <button className="primary" disabled={!name.trim() || !idOk} onClick={save}>{initial ? 'Save' : 'Create'}</button>
          </span>
        </div>
      </div>
    </Modal>
  )
}
