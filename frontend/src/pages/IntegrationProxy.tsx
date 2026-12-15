import { useEffect, useMemo, useState } from 'react'
import { api, type ApiError } from '../api'
import { Badge, Card, Empty, ErrorBox, Field, Led, ListInput, Modal, type Tone } from '../components/ui'
import { hrefOf } from '../machines'
import { useDirtyGuard } from '../router'
import type {
  Integration, IntegrationDetail, ProxyConfig, ProxyCounts, ProxyDetail, ProxyHostSpec, ProxyImportEntry, ProxyItem,
  ProxyNotImported, ProxyOptions, ProxyStatus, SecretMeta, MachineRef,
} from '../types'
import { when } from './jobUtils'

type RowStatus = ProxyStatus | 'unchecked'
/** What the diff calls a proxy host, in the words and lamps of the UI. */
const STATUS: Record<RowStatus, { tone: Tone | 'none'; word: string; help: string }> = {
  conflict: { tone: 'bad', word: 'conflict', help: 'A proxy host with these domains exists, differs and is not Proxer’s. It is left alone until you take it over.' },
  error: { tone: 'bad', word: 'error', help: 'Proxer cannot work out this host (machine, certificate or access list). It is left alone.' },
  create: { tone: 'warn', word: 'missing', help: 'Not on the proxy yet. An apply creates it.' },
  update: { tone: 'drift', word: 'different', help: 'Proxer’s host differs from what is wanted. An apply updates it.' },
  delete: { tone: 'warn', word: 'to remove', help: 'Proxer owns it and nothing wants it any more. An apply removes it.' },
  ok: { tone: 'ok', word: 'ok', help: 'On the proxy as wanted.' },
  unchecked: { tone: 'none', word: 'not checked', help: 'Changed or added since the last check. Run Check.' },
  foreign: { tone: 'off', word: 'foreign', help: 'Another proxy host. Proxer never touches it.' },
}
const ORDER: RowStatus[] = ['conflict', 'error', 'create', 'update', 'delete', 'unchecked', 'ok', 'foreign']
const SWITCHES: [keyof ProxyHostSpec, string, string][] = [
  ['ssl_forced', 'Force SSL', 'Redirect http to https. Needs a certificate.'],
  ['http2', 'HTTP/2', 'Needs a certificate.'],
  ['hsts', 'HSTS', 'Needs Force SSL.'],
  ['hsts_subdomains', 'HSTS for subdomains', 'Needs HSTS.'],
  ['block_exploits', 'Block common exploits', ''],
  ['websockets', 'WebSocket support', ''],
  ['caching', 'Cache assets', ''],
]
const keyOf = (domains: string[]) => [...new Set(domains.map((d) => d.trim().toLowerCase()).filter(Boolean))].sort().join(',')
const blankHost = (): ProxyHostSpec => ({
  domains: [], scheme: 'http', forward_host: '', vm: null, forward_port: 80, certificate: null, ssl_forced: false, http2: false,
  hsts: false, hsts_subdomains: false, block_exploits: false, websockets: false, caching: false, access_list: null, advanced_config: '', enabled: true,
})
const show = (v: unknown) => (v == null || v === '' ? '—' : Array.isArray(v) ? v.join(', ') : typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v))
const certLabel = (c: string | null | undefined) => (!c ? '—' : c.startsWith('npm:') ? `on the proxy: ${c.slice(4)}` : c)

/** "3 ok · 1 missing · 1 conflict": the counts of the last proxy check as badges. */
export function ProxySummary({ counts }: { counts: ProxyCounts | null }) {
  if (!counts) return <span className="muted small">no check yet</span>
  return (
    <span className="row gap wrap center">
      <Badge tone="ok">{counts.ok} ok</Badge>
      {counts.create > 0 && <Badge tone="warn">{counts.create} missing</Badge>}
      {counts.update > 0 && <Badge tone="drift">{counts.update} different</Badge>}
      {counts.conflict > 0 && <Badge tone="bad">{counts.conflict} conflict{counts.conflict > 1 ? 's' : ''}</Badge>}
      {counts.error > 0 && <Badge tone="bad">{counts.error} error{counts.error > 1 ? 's' : ''}</Badge>}
      {counts.delete > 0 && <Badge tone="warn">{counts.delete} to remove</Badge>}
    </span>
  )
}

type Row = { key: string; status: RowStatus; spec: ProxyHostSpec | null; index: number; item: ProxyItem | null; address: string | null; problem: string | null }

/**
 * The proxy side of a connection: the wanted proxy hosts with the state of the last check, the editor of a
 * host, the import of hosts the proxy holds already and the take-over of a conflicting one. Hosts are
 * saved with the connection (PUT /api/integrations/<id>); check and apply are runs, started by the page.
 */
export default function ProxySection({ conn, canWrite, locked, onSaved }: {
  conn: Integration; canWrite: boolean; locked: boolean; onSaved: (d: IntegrationDetail) => void
}) {
  const [detail, setDetail] = useState<ProxyDetail | null>(null)
  const [vms, setVms] = useState<MachineRef[]>([])
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<{ index: number; spec: ProxyHostSpec } | null>(null)
  const [importing, setImporting] = useState(false)
  const [showForeign, setShowForeign] = useState(false)
  const [busy, setBusy] = useState(false)
  const hosts = useMemo(() => ((conn.config as ProxyConfig).proxy_hosts ?? []), [conn])

  const load = () => api.proxy(conn.id).then(setDetail).catch((e) => setError((e as Error).message))
  useEffect(() => { load(); api.machines().then(setVms).catch(() => {}) }, [conn.id, conn.config])

  const saveHosts = async (next: ProxyHostSpec[]) => {
    setBusy(true); setError(null)
    try { onSaved(await api.saveIntegration({ ...conn, config: { ...conn.config, proxy_hosts: next } })); return true }
    catch (e) { setError((e as Error).message); return false } finally { setBusy(false) }
  }
  const remove = async (row: Row) => {
    if (!row.spec || !window.confirm(`Remove ${row.key} from the wanted proxy hosts? The host on the proxy stays until the next apply, which removes it if it is Proxer’s.`)) return
    await saveHosts(hosts.filter((_, i) => i !== row.index))
  }
  const adopt = async (it: ProxyItem) => {
    if (it.id == null) return
    const theirs = it.note.includes('belong') ? ' It holds only some of the wanted domains: the next apply changes its domains too.' : ''
    if (!window.confirm(`Take over the proxy host #${it.id} for ${it.key}? Proxer may change it from then on: the next apply sets ${it.changes.map((c) => c.field).join(', ') || 'the wanted settings'}.${theirs} Nothing changes right now.`)) return
    setError(null)
    try {
      const have = it.changes.find((c) => c.field === 'domains')?.have
      setDetail(await api.adoptProxyHost(conn.id, { host_id: it.id, domains: Array.isArray(have) ? have.map(String) : it.domains }))
    } catch (e) { setError((e as Error).message); load() }
  }

  const rep = detail?.report ?? null
  const rows = useMemo(() => {
    const items = new Map((rep?.items ?? []).map((i) => [i.key, i]))
    const wanted = new Map((detail?.desired ?? []).map((d) => [d.key, d]))
    const out: Row[] = hosts.map((spec, index) => {
      const key = keyOf(spec.domains)
      const item = items.get(key) ?? null
      const d = wanted.get(key)
      const mine = item && !['delete', 'foreign'].includes(item.status) ? item : null
      return { key, spec, index, item: mine, status: d?.error ? 'error' : mine ? mine.status : 'unchecked', address: d?.address ?? null, problem: d?.error ?? null }
    })
    const used = new Set(out.map((r) => r.key))
    for (const it of rep?.items ?? []) {
      if ((it.status === 'delete' || it.status === 'foreign') && !used.has(it.key)) out.push({ key: it.key, spec: null, index: -1, item: it, status: it.status, address: null, problem: null })
    }
    return out.sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || a.key.localeCompare(b.key))
  }, [hosts, detail, rep])
  const foreign = rows.filter((r) => r.status === 'foreign')
  const shown = showForeign ? rows : rows.filter((r) => r.status !== 'foreign')
  const certs = rep?.certificates ?? []
  const editable = canWrite && !locked

  return (
    <div className="stack">
      <ErrorBox error={error} />
      {rep?.error && <div className="error" role="alert">The last {rep.mode} failed: {rep.error}</div>}
      {locked && canWrite && <p className="warn" role="status">The connection has unsaved changes: save them on the Connection tab before you edit proxy hosts.</p>}
      <Card
        title="Proxy hosts"
        actions={<span className="row gap center wrap">
          {rep && <span className="muted small">last {rep.mode} {when(rep.checked)}</span>}
          {editable && <button className="small" disabled={busy} title="Read the proxy hosts that exist on the proxy and take chosen ones into the wanted hosts. Changes nothing on the proxy." onClick={() => setImporting(true)}>Import from the proxy</button>}
          {editable && <button className="small primary" disabled={busy} onClick={() => setEditing({ index: -1, spec: blankHost() })}>+ Proxy host</button>}
        </span>}
      >
        <div className="stack tight">
          {rep && <ProxySummary counts={rep.counts} />}
          {shown.length === 0 ? (
            <Empty title="No proxy host yet">Add a proxy host, or import the ones the proxy holds already. Hosts that are not listed here are never changed.</Empty>
          ) : (
            <div className="table-wrap">
              <table className="table integ-records">
                <thead><tr><th>State</th><th>Domains</th><th>Target</th><th>Certificate</th><th>Details</th><th /></tr></thead>
                <tbody>
                  {shown.map((r) => {
                    const s = STATUS[r.status]
                    const spec = r.spec
                    const it = r.item
                    return (
                      <tr key={`${r.key}/${r.status}`} className={r.status === 'foreign' ? 'muted-row' : undefined}>
                        <td title={s.help}><span className="row gap center nowrap"><Led tone={s.tone} /> {s.word}</span></td>
                        <td className="mono small">
                          {(spec?.domains ?? it?.domains ?? []).map((d) => <div key={d}>{d}</div>)}
                          {spec && !spec.enabled && <Badge tone="off">disabled</Badge>}
                        </td>
                        <td className="mono small">
                          {spec ? <>{spec.scheme}://{spec.vm ? <a href={hrefOf(vms, spec.vm)}>{spec.vm}</a> : spec.forward_host}:{spec.forward_port}{spec.vm && <div className="muted">{r.address ?? 'no address yet'}</div>}</> : it?.target}
                        </td>
                        <td className="small">{certLabel(spec ? spec.certificate : it?.certificate)}</td>
                        <td className="small">
                          {r.problem && <div className="bad-text">{r.problem}</div>}
                          {!r.problem && it?.note && <div className={it.status === 'error' || it.status === 'conflict' ? 'bad-text' : 'muted'}>{it.note}</div>}
                          {it && it.changes.length > 0 && (
                            <ul className="integ-notes">
                              {it.changes.map((c) => <li key={c.field}><span className="mono">{c.field}</span>: is {show(c.have)}, wanted {show(c.want)}</li>)}
                            </ul>
                          )}
                          {it && it.unmapped.length > 0 && <div className="muted" title="Settings on the proxy that Proxer does not manage. They stay as they are.">not managed: {it.unmapped.join('; ')}</div>}
                          {it?.status === 'ok' && !it.owned && <Badge title="The host was there already with these settings. Proxer did not create it and will not change or remove it. Import it to make it Proxer’s.">not Proxer’s</Badge>}
                        </td>
                        <td>
                          <span className="row gap nowrap">
                            {editable && spec && <button className="small" disabled={busy} onClick={() => setEditing({ index: r.index, spec })}>Edit</button>}
                            {editable && spec && <button className="small" disabled={busy} aria-label={`Remove ${r.key}`} onClick={() => remove(r)}>Remove</button>}
                            {editable && it?.status === 'conflict' && it.id != null && <button className="small" title="Proxer may change this host from then on; the next apply sets the wanted settings" onClick={() => adopt(it)}>Take over</button>}
                          </span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          {foreign.length > 0 && (
            <div><button className="link" onClick={() => setShowForeign((v) => !v)}>{showForeign ? 'Hide' : 'Show'} {foreign.length} other proxy host{foreign.length > 1 ? 's' : ''}</button> <span className="muted small">Proxer never touches them. Import takes them into the wanted hosts.</span></div>
          )}
        </div>
      </Card>
      {certs.length > 0 && (
        <Card title="Certificates from the secret store">
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>State</th><th>Secret</th><th>On the proxy</th><th>Expires</th><th>Note</th></tr></thead>
              <tbody>
                {certs.map((c, i) => {
                  const tone: Tone = c.status === 'ok' ? 'ok' : c.status === 'error' ? 'bad' : c.status === 'remove' ? 'warn' : 'drift'
                  const word = { ok: 'ok', upload: 'to upload', replace: 'to renew', error: 'error', remove: 'to remove' }[c.status]
                  return (
                    <tr key={`${c.secret}/${c.id}/${i}`}>
                      <td><span className="row gap center nowrap"><Led tone={tone} /> {word}</span></td>
                      <td className="mono small">{c.secret ? <a href={`#/secrets/${c.secret}`}>{c.secret}</a> : '—'}</td>
                      <td className="mono small">{c.id ? `proxer:${c.secret} (#${c.id})` : '—'}</td>
                      <td className="small">{c.expires ? new Date(c.expires * 1000).toLocaleDateString() : '—'}</td>
                      <td className={c.status === 'error' ? 'small bad-text' : 'small'}>{c.note}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <p className="muted small">An apply uploads the certificate the secret store holds now, moves the hosts to it and removes the older upload once no host uses it.</p>
        </Card>
      )}
      {editing && (
        <HostEditor
          conn={conn} spec={editing.spec} isNew={editing.index < 0} vms={vms} others={hosts.filter((_, i) => i !== editing.index)}
          onClose={() => setEditing(null)}
          onSave={async (spec) => {
            const next = editing.index < 0 ? [...hosts, spec] : hosts.map((h, i) => (i === editing.index ? spec : h))
            if (await saveHosts(next)) { setEditing(null); return true }
            return false
          }}
        />
      )}
      {importing && <ImportDialog conn={conn} onClose={() => setImporting(false)} onDone={async () => { setImporting(false); onSaved(await api.integration(conn.id)) }} />}
    </div>
  )
}

/** One proxy host: domains, target (a machine or a host), certificate, switches. */
function HostEditor({ conn, spec, isNew, vms, others, onClose, onSave }: {
  conn: Integration; spec: ProxyHostSpec; isNew: boolean; vms: MachineRef[]; others: ProxyHostSpec[]
  onClose: () => void; onSave: (s: ProxyHostSpec) => Promise<boolean>
}) {
  const [h, setH] = useState<ProxyHostSpec>({ ...blankHost(), ...spec })
  const [clean] = useState(() => JSON.stringify({ ...blankHost(), ...spec }))
  const [mode, setMode] = useState<'vm' | 'host'>(spec.vm ? 'vm' : 'host')
  const [options, setOptions] = useState<ProxyOptions | null>(null)
  const [optError, setOptError] = useState<string | null>(null)
  const [secrets, setSecrets] = useState<SecretMeta[]>([])
  const [saving, setSaving] = useState(false)
  const dirty = JSON.stringify(h) !== clean
  const leave = useDirtyGuard(dirty)
  useEffect(() => {
    api.proxyOptions(conn.id).then(setOptions).catch((e) => setOptError((e as Error).message))
    api.secrets().then((s) => setSecrets(s.filter((x) => x.kind === 'certificate'))).catch(() => {})
  }, [conn.id])

  const set = (patch: Partial<ProxyHostSpec>) => setH((cur) => {
    const n = { ...cur, ...patch }
    // the rules the proxy applies itself: switches that need a certificate (or each other) go off with it
    if (!n.certificate) { n.ssl_forced = false; n.http2 = false }
    if (!n.ssl_forced) n.hsts = false
    if (!n.hsts) n.hsts_subdomains = false
    return n
  })
  const close = () => { if (!dirty || window.confirm('Discard the changes to this proxy host?')) { leave(); onClose() } }
  const taken = h.domains.find((d) => others.some((o) => o.domains.includes(d.toLowerCase())))
  const target = mode === 'vm' ? !!h.vm : !!(h.forward_host ?? '').trim()
  const ready = h.domains.length > 0 && !taken && target && h.forward_port >= 1 && h.forward_port <= 65535
  const save = async () => {
    setSaving(true)
    const out: ProxyHostSpec = { ...h, domains: h.domains.map((d) => d.toLowerCase()), vm: mode === 'vm' ? h.vm : null, forward_host: mode === 'vm' ? null : (h.forward_host ?? '').trim() }
    leave()
    if (!(await onSave(out))) setSaving(false)
  }
  const own = (options?.certificates ?? []).filter((c) => !c.secret)
  const cert = h.certificate ?? ''
  const known = !cert || secrets.some((s) => s.name === cert) || own.some((c) => c.ref === cert)
  const lists = [...new Set([...(options?.access_lists ?? []), ...(h.access_list ? [h.access_list] : [])])]
  const disabled = (k: keyof ProxyHostSpec) => (k === 'ssl_forced' || k === 'http2' ? !h.certificate : k === 'hsts' ? !h.ssl_forced : k === 'hsts_subdomains' ? !h.hsts : false)

  return (
    <Modal title={isNew ? 'New proxy host' : `Proxy host ${keyOf(spec.domains)}`} onClose={close} className="wide">
      <div className="form">
        {optError && <p className="warn-text small" role="status">The proxy could not be read ({optError}): its own certificates and access lists are not offered.</p>}
        <Field label="Domain names" hint={taken ? `${taken} is already in another proxy host.` : 'One per line or comma separated. The set of domains identifies the host: Proxer finds it again by them.'}>
          <ListInput className="mono" value={h.domains} placeholder="git.example.com" onChange={(domains) => set({ domains })} />
        </Field>
        <div className="row gap wrap">
          <Field label="Scheme" hint="How the proxy talks to the target.">
            <select value={h.scheme} onChange={(e) => set({ scheme: e.target.value as ProxyHostSpec['scheme'] })}><option>http</option><option>https</option></select>
          </Field>
          <Field label="Target">
            <select value={mode} onChange={(e) => setMode(e.target.value as 'vm' | 'host')}>
              <option value="vm">a machine of Proxer</option>
              <option value="host">a host name or address</option>
            </select>
          </Field>
          {mode === 'vm' ? (
            <Field label="Machine" hint="Its address is looked up at every check and apply: a VM’s static address, else the one Proxer last saw; a physical host’s own address.">
              <select value={h.vm ?? ''} onChange={(e) => set({ vm: e.target.value || null })}>
                <option value="" disabled>Choose…</option>
                {h.vm && !vms.some((v) => v.name === h.vm) && <option value={h.vm}>{h.vm} (not in the workspace)</option>}
                {vms.map((v) => <option key={v.name} value={v.name}>{v.name}{v.address ? ` (${v.address})` : ''}</option>)}
              </select>
            </Field>
          ) : (
            <Field label="Host" hint="Without scheme, port or path."><input className="mono" value={h.forward_host ?? ''} placeholder="192.168.1.20" onChange={(e) => set({ forward_host: e.target.value })} /></Field>
          )}
          <Field label="Port"><input className="num" type="number" min={1} max={65535} value={h.forward_port || ''} onChange={(e) => set({ forward_port: Number(e.target.value) })} /></Field>
        </div>
        <Field label="Certificate" hint="From the secret store: Proxer uploads it to the proxy and replaces it there when the store holds a newer one. On the proxy: one it issued or holds itself; Proxer only assigns it.">
          <select value={cert} onChange={(e) => set({ certificate: e.target.value || null })}>
            <option value="">none (http only)</option>
            {!known && <option value={cert}>{certLabel(cert)}</option>}
            {secrets.length > 0 && <optgroup label="Secret store">{secrets.map((s) => <option key={s.name} value={s.name}>{s.name}{s.info.dns_names?.length ? ` (${s.info.dns_names.slice(0, 3).join(', ')})` : ''}</option>)}</optgroup>}
            {own.length > 0 && <optgroup label="On the proxy">{own.map((c) => <option key={c.id} value={c.ref}>{c.name || `#${c.id}`}{c.custom ? ' (custom)' : ' (issued by the proxy)'}</option>)}</optgroup>}
          </select>
        </Field>
        <div className="row gap wrap">
          {SWITCHES.map(([k, label, hint]) => (
            <label key={k} className="check" title={hint}><input type="checkbox" checked={!!h[k]} disabled={disabled(k)} onChange={(e) => set({ [k]: e.target.checked } as Partial<ProxyHostSpec>)} /> {label}</label>
          ))}
        </div>
        <div className="row gap wrap">
          <Field label="Access list" hint="By its name on the proxy. Access lists are edited there.">
            <select value={h.access_list ?? ''} onChange={(e) => set({ access_list: e.target.value || null })}>
              <option value="">publicly accessible</option>
              {lists.map((n) => <option key={n}>{n}</option>)}
            </select>
          </Field>
          <label className="check"><input type="checkbox" checked={h.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
        </div>
        <Field label="Advanced configuration (optional)" hint="Extra nginx configuration for this host, as in NPM’s Advanced tab. NPM lets only administrators set it.">
          <textarea className="mono" rows={3} spellCheck={false} value={h.advanced_config} onChange={(e) => set({ advanced_config: e.target.value })} />
        </Field>
        <div className="row gap center modal-foot">
          <button className="primary" disabled={!ready || saving || (!isNew && !dirty)} onClick={save}>{saving ? 'Saving…' : isNew ? 'Add proxy host' : 'Save'}</button>
          <button onClick={close}>Cancel</button>
          <span className="muted small">Saved into the connection (one commit). The proxy changes with the next apply.</span>
        </div>
      </div>
    </Modal>
  )
}

/** Pick existing proxy hosts, review what would be written and what cannot be mapped, confirm. */
function ImportDialog({ conn, onClose, onDone }: { conn: Integration; onClose: () => void; onDone: () => void }) {
  const [rows, setRows] = useState<ProxyImportEntry[] | null>(null)
  const [left, setLeft] = useState<ProxyNotImported[]>([])
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [preview, setPreview] = useState<ProxyImportEntry[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api.proxyImportCandidates(conn.id).then((r) => {
      setRows(r.hosts); setLeft(r.not_imported)
      // preselect only what is new: mapping a host again would overwrite what was changed here since
      setPicked(new Set(r.hosts.filter((h) => h.action === 'add').map((h) => h.id)))
    }).catch((e) => setError((e as Error).message))
  }, [conn.id])
  const ids = [...picked].sort((a, b) => a - b)
  const toggle = (id: number) => setPicked((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const review = async () => {
    setBusy(true); setError(null)
    try { setPreview((await api.proxyImportPreview(conn.id, ids)).hosts) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const doImport = async () => {
    setBusy(true); setError(null)
    try { await api.proxyImport(conn.id, ids); onDone() } catch (e) {
      // 409: something changed since the preview; show the fresh one
      if ((e as ApiError).status === 409) await review()
      setError((e as Error).message); setBusy(false)
    }
  }
  const bad = (preview ?? []).filter((e) => e.conflicts.length > 0)
  const word = { add: 'new', update: 'changes the entry', same: 'already imported', conflict: 'cannot be imported' }

  return (
    <Modal title={preview ? 'Import proxy hosts: review' : 'Import proxy hosts'} onClose={onClose} className="wide">
      <div className="stack tight">
        <ErrorBox error={error} />
        {!rows && !error && <p className="muted">Reading the proxy…</p>}
        {rows && !preview && <>
          <p className="muted small">The import writes the chosen hosts into this connection’s wanted proxy hosts and marks them as Proxer’s. Nothing on the proxy changes. Importing a host again maps it onto the same entry.</p>
          {rows.length === 0 ? <p className="muted">The proxy has no proxy hosts.</p> : (
            <div className="table-wrap">
              <table className="table integ-records">
                <thead><tr><th /><th>Domains</th><th>Target</th><th>Certificate</th><th>Import</th></tr></thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id} className={r.action === 'conflict' ? 'muted-row' : undefined}>
                      <td><input type="checkbox" aria-label={`Import ${r.key}`} checked={picked.has(r.id)} onChange={() => toggle(r.id)} /></td>
                      <td className="mono small">{r.domains.map((d) => <div key={d}>{d}</div>)}{!r.enabled && <Badge tone="off">disabled</Badge>}</td>
                      <td className="mono small">{r.target}</td>
                      <td className="small">{r.certificate ?? '—'}</td>
                      <td className="small">
                        <Badge tone={r.action === 'conflict' ? 'bad' : r.action === 'same' ? 'ok' : 'warn'}>{word[r.action]}</Badge>
                        {r.conflicts.map((c, i) => <div key={i} className="bad-text">{c}</div>)}
                        {r.unmapped.length > 0 && <div className="muted">not mapped: {r.unmapped.join('; ')}</div>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {left.length > 0 && (
            <p className="muted small">Not imported (Proxer manages proxy hosts only): {left.map((o) => `${o.kind} ${o.domains.join(', ') || `#${o.id}`}`).join(' · ')}</p>
          )}
          <div className="row gap center modal-foot">
            <button className="primary" disabled={busy || ids.length === 0} onClick={review}>{busy ? 'Reading…' : `Review ${ids.length} host${ids.length === 1 ? '' : 's'}`}</button>
            <button onClick={onClose}>Cancel</button>
          </div>
        </>}
        {preview && <>
          {bad.length > 0 && <div className="error" role="alert">{bad.length} host{bad.length > 1 ? 's' : ''} cannot be imported. Go back and leave {bad.length > 1 ? 'them' : 'it'} out: nothing is written while a conflict remains.</div>}
          {preview.map((e) => (
            <section key={e.id} className="card" aria-label={`Proxy host ${e.key}`}>
              <header className="card-head">
                <h3><span className="row gap center"><Led tone={e.conflicts.length ? 'bad' : 'ok'} /><span className="mono">{e.key || `#${e.id}`}</span></span></h3>
                <div className="card-actions"><Badge tone={e.action === 'conflict' ? 'bad' : e.action === 'same' ? 'ok' : 'warn'}>{word[e.action]}</Badge></div>
              </header>
              {e.conflicts.length > 0 && <ul className="bad-text small" role="alert">{e.conflicts.map((c, i) => <li key={i}>{c}</li>)}</ul>}
              {e.host && (
                <div className="table-wrap"><table className="table integ-preview">
                  <tbody>
                    <tr><th>Target</th><td className="mono small">{e.host.scheme}://{e.host.vm ? `${e.host.vm} (machine)` : e.host.forward_host}:{e.host.forward_port}{e.current && (e.current.forward_port !== e.host.forward_port || e.current.forward_host !== e.host.forward_host || e.current.vm !== e.host.vm) && <span className="warn-text"> (was {e.current.vm ?? e.current.forward_host}:{e.current.forward_port})</span>}</td></tr>
                    <tr><th>Certificate</th><td className="small">{certLabel(e.host.certificate)}{e.host.certificate?.startsWith('npm:') && <span className="muted"> (referenced: its key stays on the proxy)</span>}</td></tr>
                    <tr><th>Switches</th><td className="small">{SWITCHES.filter(([k]) => e.host?.[k]).map(([, l]) => l).join(', ') || 'none'}{e.host.enabled ? '' : ' · disabled'}</td></tr>
                    <tr><th>Access list</th><td className="small">{e.host.access_list ?? 'publicly accessible'}</td></tr>
                    {e.host.advanced_config && <tr><th>Advanced configuration</th><td className="small">{e.host.advanced_config.split('\n').length} line(s)</td></tr>}
                  </tbody>
                </table></div>
              )}
              {e.unmapped.length > 0 && <p className="warn-text small">Not mapped (stays on the proxy as it is, Proxer does not manage it): {e.unmapped.join('; ')}</p>}
            </section>
          ))}
          <div className="row gap center modal-foot">
            <button className="primary" disabled={busy || bad.length > 0} onClick={doImport}>{busy ? 'Importing…' : `Import ${preview.length} host${preview.length === 1 ? '' : 's'}`}</button>
            <button disabled={busy} onClick={() => setPreview(null)}>Back</button>
          </div>
        </>}
      </div>
    </Modal>
  )
}
