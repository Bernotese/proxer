import { useEffect, useMemo, useState } from 'react'
import { ask } from '../components/Confirm'
import { plural } from '../hub'
import { api, type ApiError } from '../api'
import { Badge, Card, Empty, ErrorBox, Led, Modal, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { MoveToJob } from '../components/MoveToJob'
import { ProxyHostFields } from '../components/ProxyHostFields'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { hrefOf } from '../machines'
import { SWITCHES, blankHost, certLabel, hostOptions, hostReady, keyOf } from '../proxyHosts'
import { useDirtyGuard } from '../router'
import { changeStep } from '../steps'
import type {
  Integration, IntegrationDetail, MachineRef, ProxyConfig, ProxyCounts, ProxyDetail, ProxyHostOpts, ProxyHostSpec, ProxyImportEntry,
  ProxyItem, ProxyNotImported, ProxyStatus,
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
const show = (v: unknown) => (v == null || v === '' ? '—' : Array.isArray(v) ? v.join(', ') : typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v))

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

/** The job a new host goes into, as a step. */
const JOB = 'proxy-hosts'
/** `job`, `app`: whose host it is; neither: an entry of the connection, `index` its place there. */
type Row = {
  key: string; status: RowStatus; spec: ProxyHostSpec | null; index: number; job: string | null; app: string | null
  item: ProxyItem | null; address: string | null; problem: string | null
}

/**
 * The proxy side of a connection (`said`: its message, which the page shows already): the wanted proxy hosts with the state of the last check, the editor of a
 * host, the import of hosts the proxy holds already and the take-over of a conflicting one. A new host becomes a step
 * of a job; one that is there changes where it stands. Check and apply are runs, started by the page (Proxy.tsx).
 */
export default function ProxySection({ conn, said, canWrite, onSaved }: {
  conn: Integration; said?: string; canWrite: boolean; onSaved: (d: IntegrationDetail) => void
}) {
  const [detail, setDetail] = useState<ProxyDetail | null>(null)
  const [vms, setVms] = useState<MachineRef[]>([])
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<{ row: Row | null; host: ProxyHostOpts } | null>(null)
  const [importing, setImporting] = useState(false)
  const [showForeign, setShowForeign] = useState(false)
  const [busy, setBusy] = useState(false)
  const [stale, setStale] = useState(false)
  const hosts = useMemo(() => ((conn.config as ProxyConfig).proxy_hosts ?? []), [conn])

  const load = () => api.proxy(conn.id).then(setDetail).catch((e) => setError((e as Error).message))
  useEffect(() => { load() }, [conn.id, conn.config])
  useEffect(() => { api.machines().then(setVms).catch(() => {}) }, [])

  const saveHosts = async (next: ProxyHostSpec[]) => {
    setBusy(true); setError(null)
    try { onSaved(await api.saveIntegration({ ...conn, config: { ...conn.config, proxy_hosts: next } })); return true }
    catch (e) { setError((e as Error).message); return false } finally { setBusy(false) }
  }
  /** Write one host where it stands: in its job, in the connection or, when it is new, in the job for new ones. `null` removes it. */
  const put = async (row: Row | null, host: ProxyHostOpts | null) => {
    if (row && !row.job) return saveHosts(hosts.flatMap((h, i) => (i !== row.index ? [h] : host ? [{ ...blankHost(), ...host }] : [])))
    setBusy(true); setError(null)
    try {
      if (row?.job) {
        await changeStep(row.job, (s) => s.action === 'proxy-host' && s.target === conn.id && keyOf((s.options as ProxyHostOpts).domains ?? []) === row.key, host)
        try { setDetail(await api.proxy(conn.id)) } catch (e) {
          setStale(true)
          setError(`It is saved, but this page could not be brought up to date (${(e as Error).message}). Reload it before you change something.`)
        }
      } else if (host) setDetail(await api.addProxyHost(conn.id, host))
      return true
    } catch (e) { setError((e as Error).message); return false } finally { setBusy(false) }
  }
  const move = async () => {
    const r = await api.proxyToJob(conn.id)
    try { onSaved(await api.integration(conn.id)) } catch (e) {
      // the connection on this page still has the hosts: saving it would bring them back
      setStale(true)
      throw new Error(`The hosts are in the job ${r.job} now, but this page could not be brought up to date (${(e as Error).message}). Reload it before you change something.`)
    }
    return r.moved
  }
  const remove = async (row: Row) => {
    if (!row.spec || !await ask(`Remove ${row.key} from the wanted proxy hosts? The host on the proxy stays until the next apply, which removes it if it is Proxer’s.`, { action: 'Remove', danger: true })) return
    await put(row, null)
  }
  const adopt = async (it: ProxyItem) => {
    if (it.id == null) return
    const theirs = it.note.includes('belong') ? ' It holds only some of the wanted domains: the next apply changes its domains too.' : ''
    if (!await ask(`Take over the proxy host #${it.id} for ${it.key}? Proxer may change it from then on: the next apply sets ${it.changes.map((c) => c.field).join(', ') || 'the wanted settings'}.${theirs} Nothing changes right now.`, { action: 'Take over' })) return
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
    const row = (spec: ProxyHostSpec, index: number, job: string | null, app: string | null): Row => {
      const key = keyOf(spec.domains)
      const item = items.get(key) ?? null
      const d = wanted.get(key)
      const mine = item && !['delete', 'foreign'].includes(item.status) ? item : null
      return { key, spec, index, job, app, item: mine, status: d?.error ? 'error' : mine ? mine.status : 'unchecked', address: d?.address ?? null, problem: d?.error ?? null }
    }
    const out = [
      ...hosts.map((spec, index) => row(spec, index, null, null)),
      ...(detail?.desired ?? []).filter((d) => d.job || d.app).map((d) => row({ ...blankHost(), ...d }, -1, d.job ?? null, d.app ?? null)),
    ]
    const used = new Set(out.map((r) => r.key))
    for (const it of rep?.items ?? []) {
      if ((it.status === 'delete' || it.status === 'foreign') && !used.has(it.key)) out.push({ key: it.key, spec: null, index: -1, job: null, app: null, item: it, status: it.status, address: null, problem: null })
    }
    return out.sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || a.key.localeCompare(b.key))
  }, [hosts, detail, rep])
  const foreign = rows.filter((r) => r.status === 'foreign')
  const shown = showForeign ? rows : rows.filter((r) => r.status !== 'foreign')
  const certs = rep?.certificates ?? []
  const entries = (r: Row): MenuEntry[] => {
    const { spec, item: it } = r
    return [
      ...(it?.status === 'conflict' && it.id != null ? [{ label: 'Take over…', icon: 'lock', note: 'Proxer may change this host from then on.', disabled: busy, onPick: () => adopt(it) }] : []),
      ...(spec && !r.app ? [{ label: 'Edit', icon: 'edit', disabled: busy, onPick: () => setEditing({ row: r, host: hostOptions(spec) }) }, { label: 'Remove…', icon: 'trash', disabled: busy, onPick: () => remove(r) }] : []),
    ]
  }

  return (
    <div className="stack">
      <ErrorBox error={error} />
      {rep?.error && rep.error !== said && <div className="error" role="alert">The last {rep.mode} failed: {rep.error}</div>}
      {canWrite && <MoveToJob count={hosts.length} what={['proxy host', 'proxy hosts']} job={JOB} where="the proxy" disabled={busy || stale} move={move} />}
      <Card
        title="Proxy hosts"
        actions={<span className="row gap center wrap">
          {rep && <span className="muted small">last {rep.mode} {when(rep.checked)}</span>}
          {canWrite && <button className="small" disabled={busy || stale} title="Read the proxy hosts that exist on the proxy and take chosen ones into the wanted hosts. Changes nothing on the proxy." onClick={() => setImporting(true)}>Import from the proxy</button>}
          {canWrite && <button className="small" disabled={busy || stale} onClick={() => setEditing({ row: null, host: hostOptions(blankHost()) })}><Icon name="plus" />New proxy host</button>}
        </span>}
      >
        <div className="stack tight">
          {rep && <ProxySummary counts={rep.counts} />}
          {shown.length === 0 ? (
            <Empty title="No proxy host yet">Add a proxy host, or import the ones the proxy holds already. Hosts that Proxer does not know are never changed.</Empty>
          ) : (
            <table className="table fold">
              <thead><tr><th>State</th><th>Domains</th><th>Leads to</th><th>Certificate</th><th>From</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {shown.map((r) => {
                  const s = STATUS[r.status]
                  const spec = r.spec
                  const it = r.item
                  const menu = canWrite && !stale ? entries(r) : []
                  return (
                    <tr key={`${r.key}/${r.status}`} className={r.status === 'foreign' ? 'muted-row' : undefined}>
                      <td title={s.help}><span className="row gap center nowrap"><Led tone={s.tone} /> {s.word}</span></td>
                      <td>
                        {(spec?.domains ?? it?.domains ?? []).map((d) => <div key={d} className="mono token">{d}</div>)}
                        {spec && !spec.enabled && <Badge tone="off">disabled</Badge>}
                        {it?.status === 'ok' && !it.owned && <Badge title="The host was there already with these settings. Proxer did not create it and will not change or remove it. Import it to make it Proxer’s.">not Proxer’s</Badge>}
                        {r.problem && <div className="small bad-text">{r.problem}</div>}
                        {!r.problem && it?.note && <div className={it.status === 'error' || it.status === 'conflict' ? 'small bad-text' : 'small muted'}>{it.note}</div>}
                        {it && it.changes.length > 0 && (
                          <ul className="integ-notes small">
                            {it.changes.map((c) => <li key={c.field}><span className="mono">{c.field}</span>: is {show(c.have)}, wanted {show(c.want)}</li>)}
                          </ul>
                        )}
                        {it && it.unmapped.length > 0 && <div className="small muted" title="Settings on the proxy that Proxer does not manage. They stay as they are.">not managed: {it.unmapped.join('; ')}</div>}
                      </td>
                      <td className="fold-wide">
                        <span className="mono token">{spec ? <>{spec.scheme}://{spec.vm ? <a href={hrefOf(vms, spec.vm)}>{spec.vm}</a> : spec.forward_host}:{spec.forward_port}</> : it?.target}</span>
                        {spec?.vm && <div className="small muted">{r.address ?? 'no address yet'}</div>}
                      </td>
                      <td className="small token">{(spec ? spec.certificate : it?.certificate) ? certLabel(spec ? spec.certificate : it?.certificate) : <span className="muted">no certificate</span>}</td>
                      <td className="small">{r.job ? <a href={`#/jobs/def/${r.job}`}>job {r.job}</a> : r.app ? <a href={`#/apps/${r.app}`}>app {r.app}</a> : spec ? 'this connection' : ''}</td>
                      <td className="fold-menu">{menu.length > 0 && <RowMenu of={r.key} entries={menu} />}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
          {foreign.length > 0 && (
            <div><button className="link" onClick={() => setShowForeign((v) => !v)}>{showForeign ? 'Hide' : 'Show'} {foreign.length} other proxy host{foreign.length > 1 ? 's' : ''}</button> <span className="muted small">Proxer never touches them. Import takes them into the wanted hosts.</span></div>
          )}
        </div>
      </Card>
      {certs.length > 0 && (
        <Card title="Certificates from the secret store">
          <table className="table fold">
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
          <p className="muted small">An apply uploads the certificate the secret store holds now, moves the hosts to it and removes the older upload once no host uses it.</p>
        </Card>
      )}
      {editing && (
        <HostEditor
          conn={conn.id} host={editing.host} job={editing.row ? editing.row.job : JOB} isNew={!editing.row} vms={vms} error={error}
          others={rows.filter((r) => r.spec && r.key !== editing.row?.key).flatMap((r) => r.spec!.domains)}
          onClose={() => setEditing(null)}
          onSave={async (host) => {
            const ok = await put(editing.row, host)
            if (ok) setEditing(null)
            return ok
          }}
        />
      )}
      {importing && <ImportDialog conn={conn} onClose={() => setImporting(false)} onDone={async () => { setImporting(false); await load(); onSaved(await api.integration(conn.id)) }} />}
    </div>
  )
}

/** One proxy host. A new one becomes a step of a job; one that is there changes where it stands. */
function HostEditor({ conn, host, job, isNew, vms, error, others, onClose, onSave }: {
  conn: string; host: ProxyHostOpts; job: string | null; isNew: boolean; vms: MachineRef[]; error: string | null; others: string[]
  onClose: () => void; onSave: (h: ProxyHostOpts) => Promise<boolean>
}) {
  const [h, setH] = useState(host)
  const [saving, setSaving] = useState(false)
  const dirty = JSON.stringify(h) !== JSON.stringify(host)
  const leave = useDirtyGuard(dirty)
  const close = () => { if (!dirty || window.confirm('Discard the changes to this proxy host?')) { leave(); onClose() } }
  const taken = h.domains.find((d) => others.includes(d.toLowerCase()))
  const save = async () => {
    setSaving(true)
    leave()
    if (!(await onSave({ ...h, domains: h.domains.map((d) => d.toLowerCase()) }))) setSaving(false)
  }
  return (
    <Modal title={isNew ? 'New proxy host' : `Proxy host ${keyOf(host.domains)}`} onClose={close} className="wide">
      <ProxyHostFields conn={conn} host={h} vms={vms} taken={taken} onChange={setH} />
      <ErrorBox error={error} />
      <div className="row gap center modal-foot">
        <button className="primary" disabled={!hostReady(h) || !!taken || saving || (!isNew && !dirty)} onClick={save}>{saving ? 'Saving…' : isNew ? 'Add proxy host' : 'Save'}</button>
        <button onClick={close}>Cancel</button>
        <span className="muted small">{job ? `${isNew ? 'Becomes' : 'Changes'} a step of the job ${job} (one commit). The proxy changes when the job or an apply runs.` : 'Saved into the connection (one commit). The proxy changes with the next apply.'}</span>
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
          <p className="muted small">The import makes a step of the job {JOB} from each chosen host and marks it as Proxer’s. Nothing on the proxy changes. A host that is wanted already is changed where it stands.</p>
          {rows.length === 0 ? <p className="muted">The proxy has no proxy hosts.</p> : (
            <div className="table-wrap">
              <table className="table integ-records">
                <thead><tr><th><span className="sr-only">Select or open</span></th><th>Domains</th><th>Target</th><th>Certificate</th><th>Import</th></tr></thead>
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
                <h2><span className="row gap center"><Led tone={e.conflicts.length ? 'bad' : 'ok'} /><span className="mono">{e.key || `#${e.id}`}</span></span></h2>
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
                    {e.host.advanced_config && <tr><th>Advanced configuration</th><td className="small">{plural(e.host.advanced_config.split('\n').length, 'line')}</td></tr>}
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
