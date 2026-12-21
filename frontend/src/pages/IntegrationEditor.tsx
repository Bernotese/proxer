import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Badge, Card, Empty, ErrorBox, Field, FormArea, Led, ReadOnlyNote, type Tone } from '../components/ui'
import { SecretRefButton } from '../components/SecretRef'
import { hrefOf } from '../machines'
import { go, setFlash, useDirtyGuard } from '../router'
import { useRole } from '../me'
import type {
  DnsConfig, DnsItem, DnsRecordSpec, DnsStatus, HostScope, Integration, IntegrationDetail, IntegrationTest, IntegrationType, MachineRef,
} from '../types'
import { KeepFields } from './Backups'
import { DnsSummary, connectionState } from './Integrations'
import NasSection, { NasOverviewPanel } from './IntegrationNas'
import ProxySection from './IntegrationProxy'
import { HostPicker } from './JobEditor'
import { when } from './jobUtils'

const ID_RE = /^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?$/
const ALL: HostScope = { all: true, names: [], tags: [], exclude: [] }
const dnsDefaults = (): DnsConfig => ({ zone: '', records: [], machines: { enabled: true, hosts: ALL, pattern: '{name}.{zone}', ttl: null } })
const blank = (): Integration => ({
  id: '', name: '', type: '', endpoint: '', credentials: { secret: null, username: null }, tls: { verify: true, ca: null }, enabled: true, config: {},
})
/** The keys every DNS connection has; anything else in a provider's schema is drawn as a plain field. */
const DNS_KEYS = new Set(['zone', 'records', 'machines'])
/** Edited on the tab Datasets and shares. */
const NAS_KEYS = new Set(['datasets', 'nfs', 'smb'])
const BACKUP_KEYS = new Set(['keep'])

/** What the diff calls a record, in the words and lamps of the UI. */
const STATUS: Record<DnsStatus, { tone: Tone; word: string; help: string }> = {
  conflict: { tone: 'bad', word: 'conflict', help: 'A record with this name exists, has another value and is not Proxer’s. It is left alone until you take it over.' },
  create: { tone: 'warn', word: 'missing', help: 'Not on the server yet. An apply creates it.' },
  update: { tone: 'drift', word: 'different', help: 'Proxer’s record has another value. An apply updates it.' },
  delete: { tone: 'warn', word: 'to remove', help: 'Proxer created it and nothing wants it any more. An apply removes it.' },
  ok: { tone: 'ok', word: 'ok', help: 'On the server as wanted.' },
  foreign: { tone: 'off', word: 'foreign', help: 'Another record in the zone. Proxer never touches it.' },
}
const ORDER: DnsStatus[] = ['conflict', 'create', 'update', 'delete', 'ok', 'foreign']
const sourceLabel = (s: string | null) => (!s ? '' : s === 'record' ? 'explicit' : s.startsWith('vm:') ? s.slice(3) : s)

export default function IntegrationEditor({ id }: { id?: string }) {
  const { canWrite, role } = useRole()
  const [types, setTypes] = useState<IntegrationType[]>([])
  const [detail, setDetail] = useState<IntegrationDetail | null>(null)
  const [draft, setDraft] = useState<Integration | null>(id ? null : blank())
  const [clean, setClean] = useState(() => JSON.stringify(draft))
  const [vms, setVms] = useState<MachineRef[]>([])
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [test, setTest] = useState<IntegrationTest | 'running' | null>(null)
  const [tab, setTab] = useState<'records' | 'shares' | 'connection'>(id ? 'records' : 'connection')
  const dirty = !!draft && JSON.stringify(draft) !== clean
  const leave = useDirtyGuard(dirty && canWrite)

  const take = (d: IntegrationDetail) => {
    const { label: _l, capabilities: _c, status: _s, dns_counts: _n, dns_checked: _k, proxy_counts: _pn, proxy_checked: _pk, nas_counts: _nn, nas_checked: _nk, pbs_counts: _bn, pbs_checked: _bk, dns: _d, owned: _o, desired: _w, notes: _t, ...conn } = d
    setDetail(d); setDraft(conn); setClean(JSON.stringify(conn))
  }
  useEffect(() => {
    api.integrationTypes().then(setTypes).catch((e) => setError(e.message))
    api.machines().then(setVms).catch(() => {})
    if (id) api.integration(id).then(take).catch((e) => setError(e.message))
  }, [id])

  const type = useMemo(() => types.find((t) => t.type === draft?.type), [types, draft?.type])
  const saved = useMemo(() => JSON.parse(clean) as Integration | null, [clean])
  const isDns = !!type?.capabilities.includes('dns')
  const isProxy = !!type?.capabilities.includes('proxy')
  const isNas = !!type?.capabilities.includes('nas')
  const isBackup = !!type?.capabilities.includes('backup')
  const hasTabs = isDns || isProxy || isNas
  if (!draft) return <><header className="page-head"><h1>Connection</h1></header><ErrorBox error={error} /></>

  const set = (patch: Partial<Integration>) => { setDraft({ ...draft, ...patch }); setTest(null) }
  const cfg = draft.config as DnsConfig
  const setCfg = (patch: Record<string, unknown>) => set({ config: { ...draft.config, ...patch } })
  const pickType = (t: string) => {
    const info = types.find((x) => x.type === t)
    set({ type: t, config: info?.capabilities.includes('dns') ? { ...dnsDefaults(), zone: (cfg.zone as string) ?? '' } : info?.capabilities.includes('proxy') ? { proxy_hosts: [] } : {},
      endpoint: draft.endpoint || (info?.default_endpoint.includes('cloudflare') ? info.default_endpoint : '') })
  }
  const idOk = ID_RE.test(draft.id) && !['new', 'edit', 'types', 'test'].includes(draft.id)
  const ready = idOk && !!draft.type && !!draft.endpoint && (!isDns || !!cfg.zone)

  const save = async () => {
    setSaving(true); setError(null)
    try {
      const saved = await api.saveIntegration(draft, !id)
      take(saved)
      if (!id) { leave(); go(`/integrations/${saved.id}`) }
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const remove = async () => {
    if (!id || !window.confirm(`Remove the connection ${id}? ${isProxy ? 'Proxy hosts and certificates on the proxy' : isNas ? 'Datasets and shares on the NAS' : isBackup ? 'The backups and the settings of the backup server' : 'Records Proxer created on the server'} stay there.`)) return
    try { const r = await api.deleteIntegration(id); leave(); setFlash(r.note ?? null); go('/integrations') } catch (e) { setError((e as Error).message) }
  }
  const runTest = async () => {
    setTest('running'); setError(null)
    try { setTest(await api.testIntegration(draft.id || 'draft', draft)) } catch (e) { setTest(null); setError((e as Error).message) }
  }
  const run = async (action: 'dns-check' | 'dns-apply' | 'proxy-check' | 'proxy-apply' | 'nas-check' | 'nas-apply' | 'pbs-check' | 'pbs-apply') => {
    setError(null)
    try { const job = await api.startJob(action, id); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const adopt = async (it: DnsItem) => {
    if (!id || !it.have) return
    if (!window.confirm(`Take over ${it.name} (${it.have_type ?? it.type} ${it.have})? Proxer may change this record from then on: the next apply sets it to ${it.want}. Nothing changes right now.`)) return
    setError(null)
    try { take(await api.adoptDnsRecord(id, { name: it.name, type: it.have_type ?? it.type, expected: it.have })) } catch (e) { setError((e as Error).message) }
  }
  const state = detail ? connectionState(detail) : null

  return (
    <>
      <header className="page-head">
        <div>
          <p className="muted small"><a href="#/integrations">Integrations</a> /</p>
          <h1>{id ? (draft.name || id) : 'New connection'}</h1>
          {state && detail && (
            <p className="muted row gap center wrap">
              <Led tone={state.tone} label={state.text} /> {detail.label} · <span className="mono small">{detail.endpoint}</span>
              {detail.status && <span className={detail.status.ok ? '' : 'bad-text'}>· {detail.status.message} <span className="muted small">({when(detail.status.checked)})</span></span>}
            </p>
          )}
        </div>
        <div className="row gap center">
          {canWrite && id && isDns && !dirty && draft.enabled && <>
            <button title="Compare the records on the server with what Proxer wants. Changes nothing." onClick={() => run('dns-check')}>Check</button>
            <button className="primary" title="Create and update the records; remove Proxer’s own that are no longer wanted. Conflicts are left alone." onClick={() => run('dns-apply')}>Apply</button>
          </>}
          {canWrite && id && isProxy && !dirty && draft.enabled && <>
            <button title="Compare the proxy hosts and certificates on the proxy with what Proxer wants. Changes nothing." onClick={() => run('proxy-check')}>Check</button>
            <button className="primary" title="Create and update the proxy hosts, upload renewed certificates, remove Proxer’s own hosts that are no longer wanted. Conflicts are left alone." onClick={() => run('proxy-apply')}>Apply</button>
          </>}
          {canWrite && id && isNas && !dirty && draft.enabled && <>
            <button title="Compare the datasets and shares on the NAS with what Proxer wants. Changes nothing." onClick={() => run('nas-check')}>Check</button>
            <button className="primary" title="Create and update the datasets, volumes and shares; remove Proxer’s own shares that are no longer wanted (their files stay). Conflicts are left alone, data is never deleted." onClick={() => run('nas-apply')}>Apply</button>
          </>}
          {canWrite && id && isBackup && !dirty && draft.enabled && <>
            <button title="Compare retention, garbage collection and verification on the backup server with this connection. Changes nothing." onClick={() => run('pbs-check')}>Check</button>
            <button className="primary" title="Set retention, garbage collection and verification on the backup server. Removes no backup itself." onClick={() => run('pbs-apply')}>Apply</button>
          </>}
        </div>
      </header>
      <ErrorBox error={error} />
      {id && isBackup && <p className="status-line"><a className="text-link" href="#/backups">Backups of the machines and the setup, step by step</a></p>}
      {id && hasTabs && (
        <div className="tabs" role="tablist">
          <button role="tab" aria-selected={tab === 'records'} className={tab === 'records' ? 'tab active' : 'tab'} onClick={() => setTab('records')}>{isProxy ? 'Proxy hosts' : isNas ? 'Overview' : 'DNS records'}</button>
          {isNas && <button role="tab" aria-selected={tab === 'shares'} className={tab === 'shares' ? 'tab active' : 'tab'} onClick={() => setTab('shares')}>Datasets and shares</button>}
          <button role="tab" aria-selected={tab === 'connection'} className={tab === 'connection' ? 'tab active' : 'tab'} onClick={() => setTab('connection')}>{isDns ? 'Connection and wanted records' : 'Connection'}{dirty ? ' •' : ''}</button>
        </div>
      )}

      {id && isDns && tab === 'records' && detail && <Records machines={vms} detail={detail} canWrite={canWrite} onAdopt={adopt} />}
      {id && isProxy && tab === 'records' && detail && saved && <ProxySection conn={saved} canWrite={canWrite} locked={dirty} onSaved={take} />}
      {id && isNas && tab === 'records' && <NasOverviewPanel id={id} />}
      {id && isNas && tab === 'shares' && saved && <NasSection conn={saved} canWrite={canWrite} locked={dirty} onSaved={take} />}

      {(tab === 'connection' || !id || !hasTabs) && (
        <FormArea readOnly={!canWrite}>
          <div className="split">
            <div className="stack">
              <Card title="Application">
                <div className="form">
                  <Field label="Type" hint={type ? type.products : 'What Proxer talks to.'}>
                    <select value={draft.type} disabled={!!id} onChange={(e) => pickType(e.target.value)}>
                      <option value="" disabled>Choose…</option>
                      {types.map((t) => <option key={t.type} value={t.type}>{t.label}</option>)}
                    </select>
                  </Field>
                  <div className="row gap">
                    <Field label="ID" hint={id ? 'Fixed: the file is integrations/<id>.yaml.' : draft.id && !idOk ? 'Lowercase letters, digits, dots and dashes.' : 'For example lab-dns. Becomes the file name.'}>
                      <input className="mono" value={draft.id} disabled={!!id} placeholder="lab-dns" onChange={(e) => set({ id: e.target.value.toLowerCase() })} />
                    </Field>
                    <Field label="Name"><input value={draft.name} placeholder="Lab DNS" onChange={(e) => set({ name: e.target.value })} /></Field>
                  </div>
                  <Field label="Endpoint" hint="The address of the application’s API or web interface, http or https. Proxer never follows a redirect to somewhere else.">
                    <input className="mono" value={draft.endpoint} placeholder={type?.default_endpoint || 'https://dns.lab.example'} onChange={(e) => set({ endpoint: e.target.value.trim() })} />
                  </Field>
                  <label className="check"><input type="checkbox" checked={draft.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled (runs use this connection)</label>
                </div>
              </Card>
              <Card title="Credentials">
                <div className="form">
                  {type?.needs_username && (
                    <Field label={isProxy ? 'User name (e-mail address)' : 'User name'}><input value={draft.credentials.username ?? ''} autoComplete="off" onChange={(e) => set({ credentials: { ...draft.credentials, username: e.target.value || null } })} /></Field>
                  )}
                  <Field label="Secret" hint={type?.credentials_help || 'The name of the secret-store entry that holds the token, key or password. The value never leaves the secret store.'}>
                    <span className="row gap center">
                      <input className="mono grow" value={draft.credentials.secret ?? ''} placeholder={isProxy ? 'npm/password' : isNas ? 'truenas/api-key' : isBackup ? 'pbs/proxer' : 'dns/token'} onChange={(e) => set({ credentials: { ...draft.credentials, secret: e.target.value.trim() || null } })} />
                      <SecretRefButton plain onInsert={(name) => set({ credentials: { ...draft.credentials, secret: name } })} />
                    </span>
                  </Field>
                  {type?.permissions && <p className="muted small">Rights it needs: {type.permissions}</p>}
                  {draft.endpoint.toLowerCase().startsWith('https://') && <>
                    <label className="check"><input type="checkbox" checked={draft.tls.verify} onChange={(e) => set({ tls: { ...draft.tls, verify: e.target.checked } })} /> Verify the TLS certificate</label>
                    {!draft.tls.verify && <p className="warn-text small">Without verification anyone on the network path can pose as this application and read the credentials. Better: paste the CA below.</p>}
                    <Field label="CA certificate (PEM, optional)" hint="For a self-signed or private certificate: the certificate of the CA that signed it (or the certificate itself).">
                      <textarea className="mono" rows={3} spellCheck={false} value={draft.tls.ca ?? ''} placeholder="-----BEGIN CERTIFICATE-----" onChange={(e) => set({ tls: { ...draft.tls, ca: e.target.value || null } })} />
                    </Field>
                  </>}
                  {draft.endpoint.toLowerCase().startsWith('http://') && (type?.https_only
                    ? <p className="bad-text small">{type.label} needs an https:// address.</p>
                    : <p className="warn-text small">Plain http: the credentials cross the network unencrypted.</p>)}
                  <div className="row gap center wrap">
                    <button type="button" disabled={!draft.type || !draft.endpoint || (isDns && !cfg.zone) || test === 'running'} onClick={runTest}>{test === 'running' ? 'Testing…' : 'Test connection'}</button>
                    {test && test !== 'running' && (
                      <span className="row gap center integ-test" role="status"><Led tone={test.ok ? 'ok' : 'bad'} /><span className={test.ok ? 'ok-text' : 'bad-text'}>{test.message}</span></span>
                    )}
                  </div>
                </div>
              </Card>
              {type && !isDns && !isProxy && Object.keys(type.config_schema.properties ?? {}).length > 0 && (
                <Card title="Settings"><div className="form"><Extras type={type} config={draft.config} onChange={setCfg} skip={isBackup ? BACKUP_KEYS : NAS_KEYS} />
                  {isBackup && <KeepFields value={{ last: 0, daily: 7, weekly: 4, monthly: 3, yearly: 0, ...(draft.config.keep as object) }} onChange={(keep) => setCfg({ keep })} />}
                </div></Card>
              )}
            </div>

            {isDns && type && (
              <div className="stack">
                <Card title="Zone">
                  <div className="form">
                    <Field label="Zone" hint="The domain Proxer manages records in. Records outside it are never read or touched.">
                      <input className="mono" value={cfg.zone ?? ''} placeholder="lab.example" onChange={(e) => setCfg({ zone: e.target.value.trim().toLowerCase() })} />
                    </Field>
                    <Extras type={type} config={draft.config} onChange={setCfg} skip={DNS_KEYS} />
                  </div>
                </Card>
                <Card title="Records from the machines">
                  <div className="form">
                    <label className="check"><input type="checkbox" checked={!!cfg.machines?.enabled} onChange={(e) => setCfg({ machines: { ...dnsDefaults().machines, ...cfg.machines, enabled: e.target.checked } })} /> One record per machine, pointing at its address</label>
                    {cfg.machines?.enabled && <>
                      <HostPicker scope={cfg.machines.hosts ?? ALL} vms={vms} onChange={(hosts) => setCfg({ machines: { ...cfg.machines, hosts } })} />
                      <div className="row gap">
                        <Field label="Name pattern" hint={`{name} is the machine’s name, {zone} the zone: web01 becomes ${(cfg.machines.pattern || '{name}.{zone}').replace('{name}', 'web01').replace('{zone}', cfg.zone || 'zone')}. Further names per machine: its “Further DNS names”.`}>
                          <input className="mono" value={cfg.machines.pattern ?? ''} onChange={(e) => setCfg({ machines: { ...cfg.machines, pattern: e.target.value.trim() } })} />
                        </Field>
                        <Field label="TTL (s)" hint="Empty = the server’s default">
                          <input className="num" type="number" min={1} value={cfg.machines.ttl ?? ''} onChange={(e) => setCfg({ machines: { ...cfg.machines, ttl: e.target.value ? Number(e.target.value) : null } })} />
                        </Field>
                      </div>
                      <p className="muted small">The address is the first network card’s static address, else the address Proxer last saw; for a physical host it is the host’s own address when that is an IP. A machine without a known address gets no record; the check says so.</p>
                    </>}
                  </div>
                </Card>
                <Card title="Further records">
                  <RecordsInput records={cfg.records ?? []} zone={cfg.zone} onChange={(records) => setCfg({ records })} />
                </Card>
              </div>
            )}
          </div>
          <div className="row gap center form-actions">
            {canWrite ? <>
              <button className="primary" disabled={!ready || saving || (!!id && !dirty)} onClick={save}>{saving ? 'Saving…' : id ? 'Save' : 'Create connection'}</button>
              {id && <button className="danger" onClick={remove}>Remove</button>}
              {dirty && id && <span className="muted small">Unsaved changes. Check and Apply use the saved connection.</span>}
            </> : <ReadOnlyNote role={role} />}
          </div>
        </FormArea>
      )}
    </>
  )
}

/** Provider-specific settings, drawn from the provider's JSON Schema: text, number, yes/no or a choice. */
function Extras({ type, config, onChange, skip }: { type: IntegrationType; config: Record<string, unknown>; onChange: (patch: Record<string, unknown>) => void; skip: Set<string> }) {
  const props = Object.entries(type.config_schema.properties ?? {}).filter(([k]) => !skip.has(k))
  return (
    <>
      {props.map(([key, p]) => {
        const value = config[key] ?? p.default
        const label = p.title && p.title.toLowerCase() !== key.replace(/_/g, ' ') ? p.title : key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())
        if (p.type === 'boolean') return <label key={key} className="check"><input type="checkbox" checked={!!value} onChange={(e) => onChange({ [key]: e.target.checked })} /> {p.description ?? label}</label>
        return (
          <Field key={key} label={label} hint={p.description}>
            {p.enum
              ? <select value={String(value ?? '')} onChange={(e) => onChange({ [key]: e.target.value })}>{p.enum.map((o) => <option key={o}>{o}</option>)}</select>
              : <input className="mono" value={value == null ? '' : String(value)} onChange={(e) => onChange({ [key]: e.target.value.trim() || null })} />}
          </Field>
        )
      })}
    </>
  )
}

function RecordsInput({ records, zone, onChange }: { records: DnsRecordSpec[]; zone: string; onChange: (r: DnsRecordSpec[]) => void }) {
  const set = (i: number, patch: Partial<DnsRecordSpec>) => onChange(records.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  return (
    <div className="form">
      <p className="muted small">Records that do not come from a machine: a NAS, a printer, an alias. A name without the zone is relative to it (nas = nas.{zone || 'zone'}), @ is the zone itself.</p>
      {records.length > 0 && (
        <div className="table-wrap">
          <table className="table integ-records-input">
            <thead><tr><th>Name</th><th>Type</th><th>Value</th><th>TTL (s)</th><th /></tr></thead>
            <tbody>
              {records.map((r, i) => (
                <tr key={i}>
                  <td><input className="mono" aria-label="Name" value={r.name} placeholder="nas" onChange={(e) => set(i, { name: e.target.value.trim().toLowerCase() })} /></td>
                  <td>
                    <select aria-label="Type" value={r.type} onChange={(e) => set(i, { type: e.target.value as DnsRecordSpec['type'] })}>
                      <option>A</option><option>AAAA</option><option>CNAME</option>
                    </select>
                  </td>
                  <td><input className="mono" aria-label="Value" value={r.value} placeholder={r.type === 'CNAME' ? `web01.${zone || 'zone'}` : r.type === 'AAAA' ? 'fd00::20' : '192.168.1.20'} onChange={(e) => set(i, { value: e.target.value.trim() })} /></td>
                  <td><input className="num" aria-label="TTL" type="number" min={1} value={r.ttl ?? ''} placeholder="default" onChange={(e) => set(i, { ttl: e.target.value ? Number(e.target.value) : null })} /></td>
                  <td><button type="button" className="small" aria-label={`Remove ${r.name || 'record'}`} onClick={() => onChange(records.filter((_, j) => j !== i))}>Remove</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div><button type="button" onClick={() => onChange([...records, { name: '', type: 'A', value: '', ttl: null }])}>+ Record</button></div>
    </div>
  )
}

/** The last check: every wanted record with its state, then Proxer's leftovers, then the rest of the zone. */
function Records({ detail, machines, canWrite, onAdopt }: { detail: IntegrationDetail; machines: MachineRef[]; canWrite: boolean; onAdopt: (it: DnsItem) => void }) {
  const [showForeign, setShowForeign] = useState(false)
  const rep = detail.dns
  if (!rep) {
    return (
      <div className="stack">
        <Empty title="Not checked yet">
          {detail.enabled ? 'Check compares the records on the server with what Proxer wants and changes nothing.' : 'This connection is disabled.'}
        </Empty>
        {detail.desired.length > 0 && (
          <Card title={`Wanted records (${detail.desired.length})`}>
            <div className="table-wrap">
              <table className="table">
                <thead><tr><th>Name</th><th>Type</th><th>Value</th><th>From</th></tr></thead>
                <tbody>{detail.desired.map((d) => <tr key={`${d.name}/${d.type}`}><td className="mono small">{d.name}</td><td>{d.type}</td><td className="mono small">{d.value}</td><td className="small">{sourceLabel(d.source)}</td></tr>)}</tbody>
              </table>
            </div>
          </Card>
        )}
        <Notes notes={detail.notes} machines={machines} />
      </div>
    )
  }
  const items = [...rep.items].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || a.name.localeCompare(b.name))
  const foreign = items.filter((i) => i.status === 'foreign')
  const shown = showForeign ? items : items.filter((i) => i.status !== 'foreign')
  return (
    <div className="stack">
      {rep.error && <div className="error" role="alert">The last {rep.mode} failed: {rep.error}</div>}
      <Card title={<>Zone <span className="mono">{rep.zone ?? '—'}</span></>} actions={<span className="muted small">last {rep.mode} {when(rep.checked)}</span>}>
        <div className="stack tight">
          <DnsSummary counts={rep.counts} />
          {shown.length === 0 ? <p className="muted">No records wanted and none of Proxer’s on the server.</p> : (
            <div className="table-wrap">
              <table className="table integ-records">
                <thead><tr><th>State</th><th>Name</th><th>Type</th><th>Wanted</th><th>On the server</th><th>From</th><th /></tr></thead>
                <tbody>
                  {shown.map((it) => {
                    const s = STATUS[it.status]
                    return (
                      <tr key={`${it.name}/${it.type}/${it.status}/${it.have}`} className={it.status === 'foreign' ? 'muted-row' : undefined}>
                        <td title={s.help}><span className="row gap center nowrap"><Led tone={s.tone} /> {s.word}</span></td>
                        <td className="mono small">{it.name}</td>
                        <td>{it.type}{it.have_type && it.have_type !== it.type && <span className="muted small"> (is {it.have_type})</span>}</td>
                        <td className="mono small">{it.want ?? '—'}{it.want_ttl ? <span className="muted"> · {it.want_ttl}s</span> : null}</td>
                        <td className="mono small">
                          {it.have ?? '—'}{it.have_ttl ? <span className="muted"> · {it.have_ttl}s</span> : null}
                          {it.note && <div className="muted small integ-note">{it.note}</div>}
                        </td>
                        <td className="small">
                          {it.source?.startsWith('vm:') ? <a href={hrefOf(machines, it.source.slice(3))}>{it.source.slice(3)}</a> : sourceLabel(it.source)}
                          {it.status === 'ok' && !it.owned && <Badge title="The record was there already with this value. Proxer did not create it and will not change or remove it.">not Proxer’s</Badge>}
                        </td>
                        <td>{canWrite && it.status === 'conflict' && <button className="small" title="Proxer may change this record from then on; the next apply sets the wanted value" onClick={() => onAdopt(it)}>Take over</button>}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          {foreign.length > 0 && (
            <div><button className="link" onClick={() => setShowForeign((v) => !v)}>{showForeign ? 'Hide' : 'Show'} {foreign.length} other record{foreign.length > 1 ? 's' : ''} in the zone</button> <span className="muted small">Proxer never touches them.</span></div>
          )}
        </div>
      </Card>
      <Notes notes={rep.notes} machines={machines} />
    </div>
  )
}

function Notes({ notes, machines }: { notes: IntegrationDetail['notes']; machines: MachineRef[] }) {
  if (!notes.length) return null
  return (
    <Card title="Left out">
      <ul className="integ-notes">
        {notes.map((n, i) => <li key={i}>{n.vm ? <a href={hrefOf(machines, n.vm)}>{n.vm}</a> : n.name ? <span className="mono small">{n.name}</span> : null}{(n.vm || n.name) && ': '}{n.note}</li>)}
      </ul>
    </Card>
  )
}
