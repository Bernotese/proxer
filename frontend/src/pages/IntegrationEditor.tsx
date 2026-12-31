import { useEffect, useMemo, useState } from 'react'
import { ask } from '../components/Confirm'
import DocsLink from '../components/DocsLink'
import { api } from '../api'
import { Card, ErrorBox, Field, FormArea, Led, ReadOnlyNote } from '../components/ui'
import { HostPicker } from '../components/HostPicker'
import { SecretRefButton } from '../components/SecretRef'
import { go, setFlash, useDirtyGuard } from '../router'
import { useRole } from '../me'
import type {
  DnsConfig, HostScope, Integration, IntegrationDetail, IntegrationTest, IntegrationType, MachineRef, JobDefOut } from '../types'
import { KeepFields } from './Backups'
import { DeployedApps } from './DeployedApps'
import { PickService } from './PickService'
import { connOf, connectionState, useHealth } from './connections'
import { ago, when } from './jobUtils'

const ID_RE = /^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?$/
const ALL: HostScope = { all: true, names: [], tags: [], exclude: [] }
const dnsDefaults = (): DnsConfig => ({ zone: '', records: [], machines: { enabled: false, hosts: ALL, pattern: '{name}.{zone}', ttl: null } })
const blank = (): Integration => ({
  id: '', name: '', type: '', endpoint: '', credentials: { secret: null, username: null }, tls: { verify: true, ca: null }, enabled: true, config: {},
})
/** The keys every DNS connection has; anything else in a provider's schema is drawn as a plain field. */
const DNS_KEYS = new Set(['zone', 'records', 'machines'])
/** Edited on the page Storage. */
const NAS_KEYS = new Set(['datasets', 'nfs', 'smb'])
const BACKUP_KEYS = new Set(['keep'])

/** A new connection of this kind, with the first free ID of its type. */
function started(t: IntegrationType, taken: string[]): Integration {
  let id = t.type
  for (let n = 2; taken.includes(id); n++) id = `${t.type}-${n}`
  return { ...blank(), id, name: '', type: t.type, endpoint: t.capabilities.includes('txt') && t.default_endpoint.includes('cloudflare') ? t.default_endpoint : '',
    config: t.capabilities.includes('dns') ? dnsDefaults() as unknown as Record<string, unknown> : t.capabilities.includes('proxy') ? { proxy_hosts: [] } : {} }
}

/** One service (`id`), or a new one. A new one starts with what it is (`type`), then come its address and credentials. */
export default function IntegrationEditor({ id, type: kind }: { id?: string; type?: string }) {
  return id || kind ? <Editor id={id} kind={kind} /> : <PickService />
}

function Editor({ id, kind }: { id?: string; kind?: string }) {
  const { canWrite, role } = useRole()
  const [types, setTypes] = useState<IntegrationType[]>([])
  const [detail, setDetail] = useState<IntegrationDetail | null>(null)
  const [draft, setDraft] = useState<Integration | null>(null)
  const [clean, setClean] = useState(() => JSON.stringify(draft))
  const [jobs, setJobs] = useState<JobDefOut[]>([])
  const [vms, setVms] = useState<MachineRef[]>([])
  const [error, setError] = useState<string | null>(null)
  const [everyMachine, setEveryMachine] = useState(true)
  const [saving, setSaving] = useState(false)
  const [test, setTest] = useState<IntegrationTest | 'running' | null>(null)
  const dirty = !!draft && JSON.stringify(draft) !== clean
  const leave = useDirtyGuard(dirty && canWrite)

  const take = (d: IntegrationDetail) => {
    const conn = connOf(d)
    setDetail(d); setDraft(conn); setClean(JSON.stringify(conn))
  }
  useEffect(() => {
    Promise.all([api.integrationTypes(), id ? null : api.integrations().catch(() => null)]).then(([all, there]) => {
      setTypes(all)
      const t = all.find((x) => x.type === kind)
      if (id) return
      if (!t) { setError(`Proxer cannot connect "${kind}".`); return }
      const start = started(t, [...(there?.integrations ?? []).map((i) => i.id), ...Object.keys(there?.broken ?? {}).map((f) => f.replace(/^.*\//, '').replace(/\.yaml$/, ''))])
      setDraft(start); setClean(JSON.stringify(start))
    }).catch((e) => setError(e.message))
    api.machines().then(setVms).catch(() => {})
    if (id) api.jobDefs().then((r) => setJobs(r.jobs)).catch(() => {})
    if (id) api.integration(id).then(take).catch((e) => setError(e.message))
  }, [id, kind])

  useHealth((fresh) => setDetail((d) => d && { ...d, ...fresh.get(d.id) }))

  const type = useMemo(() => types.find((t) => t.type === draft?.type), [types, draft?.type])
  const isDns = !!type?.capabilities.includes('dns')
  const isProxy = !!type?.capabilities.includes('proxy')
  const isNas = !!type?.capabilities.includes('nas')
  const isBackup = !!type?.capabilities.includes('backup')
  const isApps = !!type?.capabilities.includes('apps')
  const isEnergy = !!type?.capabilities.includes('energy')
  const isWatched = !!type?.capabilities.includes('watch')
  // the job whose step says how many backups stay; it wins over the numbers here
  const rulesJob = jobs.find((o) => o.job.stages.some((s) => s.steps.some((x) => x.action === 'pbs-apply' && x.target === id && !!x.options.keep)))?.job.id
  if (!draft) return <><header className="page-head"><div><p className="muted small"><a href="#/integrations">External services</a> /</p><h1>{id ?? 'New service'}</h1></div></header><ErrorBox error={error} /></>

  const set = (patch: Partial<Integration>) => { setDraft({ ...draft, ...patch }); setTest(null) }
  const cfg = draft.config as DnsConfig
  // written in the connection, as before there was a job step for it
  const machinesHere = !!(detail?.config as DnsConfig | undefined)?.machines?.enabled
  const setCfg = (patch: Record<string, unknown>) => set({ config: { ...draft.config, ...patch } })
  const idOk = ID_RE.test(draft.id) && !['new', 'edit', 'types', 'test'].includes(draft.id)
  const address = draft.endpoint.toLowerCase().startsWith('tcp://') ? /^tcp:\/\/[^:]+.*:\d+$/i.test(draft.endpoint) : !!draft.endpoint
  const ready = idOk && !!draft.type && address && (!isDns || !!cfg.zone)

  const save = async () => {
    setSaving(true); setError(null)
    try {
      const saved = await api.saveIntegration(draft, !id)
      if (!id && isDns && everyMachine) {
        // the connection is there: a rule that cannot be added is a note on its page, not a failed save
        try { await api.addDnsMachines(saved.id, { hosts: ALL }) } catch (e) { setFlash(`The connection is saved, but the records for the machines were not added: ${(e as Error).message}`) }
      }
      take(saved)
      if (!id) { leave(); go(isWatched ? '/integrations' : isEnergy ? '/energy/devices' : `/${isDns ? 'dns' : isProxy ? 'proxy' : isNas ? 'storage' : 'integrations'}/${saved.id}`) }
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const remove = async () => {
    if (!id) return
    // what still names the connection: a certificate keeps pointing at one that is gone, and its renewal fails
    const uses = await api.integrationUses().then((r) => r.integrations.find((i) => i.id === id)?.uses ?? null).catch(() => null)
    const usedBy = uses ? [...uses.certificates.map((c) => `certificate ${c.name || c.id}`), ...uses.apps.map((a) => `app ${a.name || a.id}`), ...uses.jobs.map((j) => `job ${j.name || j.id}`)] : []
    if (!await ask(isWatched ? `Stop watching ${id}? Nothing changes on it.` : `Remove ${id} from Proxer? ${isProxy ? 'Proxy hosts and certificates on the proxy' : isNas ? 'Datasets and shares on the NAS' : isBackup ? 'The backups and the settings of the backup server' : isApps ? 'Its apps leave the dashboard. They and everything on it' : isEnergy ? 'The sensors and their history in Home Assistant' : 'Records Proxer created on the server'} stay there.`, { action: isWatched ? 'Stop watching' : 'Remove', danger: true, usedBy })) return
    try { const r = await api.deleteIntegration(id); leave(); setFlash(r.note ?? null); go('/integrations') } catch (e) { setError((e as Error).message) }
  }
  const runTest = async () => {
    setTest('running'); setError(null)
    try { setTest(await api.testIntegration(draft.id || 'draft', draft)) } catch (e) { setTest(null); setError((e as Error).message) }
  }
  const state = detail ? connectionState(detail) : null

  return (
    <>
      <header className="page-head">
        <div>
          <p className="muted small"><a href="#/integrations">External services</a> /{!id && <> <a href="#/integrations/new">Connect a service</a> /</>}</p>
          <h1>{id ? (draft.name || id) : isWatched ? 'Watch a web address or port' : `Connect ${type?.label ?? ''}`}</h1>
          {state && detail && (
            <p className="muted row gap center wrap">
              <Led tone={state.tone} label={state.text} /> {detail.label} · <span className="mono small">{detail.endpoint}</span>
              · <span className={state.tone === 'bad' || state.tone === 'warn' ? `${state.tone}-text` : undefined}>{state.text}</span>{detail.enabled && detail.health && <span className="small" title={when(detail.health.checked)}>(asked {ago(detail.health.checked)})</span>}
            </p>
          )}
          {state && detail?.enabled && detail.health && <p className="muted small">{state.why ?? detail.health.message}</p>}
        </div>
      </header>
      <ErrorBox error={error} />
      {id && isDns && <p className="status-line"><a className="text-link" href={`#/dns/${id}`}>DNS records of this connection, with check and apply</a></p>}
      {id && isProxy && <p className="status-line"><a className="text-link" href={`#/proxy/${id}`}>Proxy hosts of this connection, with check and apply</a></p>}
      {id && isBackup && <p className="status-line"><a className="text-link" href="#/backups">Backups of the machines and the state of this server, with check and apply</a></p>}
      {id && isNas && <p className="status-line"><a className="text-link" href={`#/storage/${id}`}>State, datasets and shares of this NAS, with check and apply</a></p>}
      {id && isApps && detail && <div className="deployed-apps"><DeployedApps d={detail} /></div>}
      {id && isEnergy && <p className="status-line"><a className="text-link" href="#/energy">What the plugs of this connection measure, and what it costs</a></p>}
      <FormArea readOnly={!canWrite}>
        <div className="split">
          <div className="stack">
            <Card title="Application">
              <div className="form">
                {type && <p className="muted small">{type.products}</p>}
                <div className="row gap">
                  <Field label="ID" hint={id ? 'Fixed: the file is integrations/<id>.yaml.' : draft.id && !idOk ? 'Lowercase letters, digits, dots and dashes.' : 'A short name for files and jobs. It stays as it is.'}>
                    <input className="mono" value={draft.id} disabled={!!id} placeholder={draft.type} onChange={(e) => set({ id: e.target.value.toLowerCase() })} />
                  </Field>
                  <Field label="Name"><input value={draft.name} placeholder={isWatched ? 'Photos on the NAS' : type?.label} onChange={(e) => set({ name: e.target.value })} /></Field>
                </div>
                {isWatched ? <WatchedAddress draft={draft} set={set} /> : <Field label="Endpoint" hint={`Its API or web interface, ${type?.https_only ? 'with https://' : 'http or https'}. Redirects are not followed.`}>
                  <input className="mono" value={draft.endpoint} placeholder={type?.default_endpoint || 'https://dns.lab.example'} onChange={(e) => set({ endpoint: e.target.value.trim() })} />
                </Field>}
                <label className="check"><input type="checkbox" checked={draft.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled ({isWatched || isApps ? `Proxer asks it every ${isApps ? 'minute' : 'few minutes'}` : isEnergy ? 'the page Energy reads from it' : 'runs use this connection'})</label>
              </div>
            </Card>
            <Card title={isWatched ? 'Does it answer?' : 'Credentials'}>
              <div className="form">
                {!isWatched && <>
                {type?.needs_username && (
                  <Field label={isProxy ? 'User name (e-mail address)' : 'User name'}><input value={draft.credentials.username ?? ''} autoComplete="off" onChange={(e) => set({ credentials: { ...draft.credentials, username: e.target.value || null } })} /></Field>
                )}
                <Field label="Secret" hint={type?.credentials_help || 'The entry in the secret store with the token, key or password.'}>
                  <span className="row gap center">
                    <input className="mono grow" value={draft.credentials.secret ?? ''} placeholder={isProxy ? 'npm/password' : isNas ? 'truenas/api-key' : isBackup ? 'pbs/proxer' : isApps ? 'deployz/token' : isEnergy ? 'homeassistant/token' : 'dns/token'} onChange={(e) => set({ credentials: { ...draft.credentials, secret: e.target.value.trim() || null } })} />
                    <SecretRefButton plain onInsert={(name) => set({ credentials: { ...draft.credentials, secret: name } })} />
                  </span>
                </Field>
                </>}
                {type?.permissions && <p className="muted small">Rights it needs: {type.permissions}</p>}
                {draft.endpoint.toLowerCase().startsWith('https://') && <>
                  <label className="check"><input type="checkbox" checked={draft.tls.verify} onChange={(e) => set({ tls: { ...draft.tls, verify: e.target.checked } })} /> Verify the TLS certificate</label>
                  {!draft.tls.verify && <p className="warn-text small">Without verification anyone on the network path can pose as this application{isWatched ? '' : ' and read the credentials'}. Better: paste the CA below.</p>}
                  <Field label="CA certificate (PEM, optional)" hint="For a private CA or a self-signed certificate: paste it here.">
                    <textarea className="mono" rows={3} spellCheck={false} value={draft.tls.ca ?? ''} placeholder="-----BEGIN CERTIFICATE-----" onChange={(e) => set({ tls: { ...draft.tls, ca: e.target.value || null } })} />
                  </Field>
                </>}
                {!isWatched && draft.endpoint.toLowerCase().startsWith('http://') && (type?.https_only
                  ? <p className="bad-text small">{type.label} needs an https:// address.</p>
                  : <p className="warn-text small">Plain http: the credentials cross the network unencrypted.</p>)}
                <div className="row gap center wrap">
                  <button type="button" disabled={!draft.type || !address || (isDns && !cfg.zone) || test === 'running'} onClick={runTest}>{test === 'running' ? 'Testing…' : 'Test connection'}</button>
                  {test && test !== 'running' && (
                    <span className="row gap center integ-test" role="status"><Led tone={test.ok ? 'ok' : 'bad'} /><span className={test.ok ? 'ok-text' : 'bad-text'}>{test.message}</span></span>
                  )}
                </div>
              </div>
            </Card>
            {type && !isDns && !isProxy && !isWatched && Object.keys(type.config_schema.properties ?? {}).length > 0 && (
              <Card title="Settings"><div className="form"><Extras type={type} config={draft.config} onChange={setCfg} skip={isBackup ? BACKUP_KEYS : NAS_KEYS} />
                {isBackup && (rulesJob ? <p className="muted small">How many backups stay is set in the job <a href={`#/jobs/def/${encodeURIComponent(rulesJob)}`}>{rulesJob}</a>.</p> : <KeepFields value={{ last: 0, daily: 7, weekly: 4, monthly: 3, yearly: 0, ...(draft.config.keep as object) }} onChange={(keep) => setCfg({ keep })} />)}
              </div></Card>
            )}
          </div>

          {isDns && type && (
            <div className="stack">
              <Card title="Zone">
                <div className="form">
                  <Field label="Zone" hint="The domain Proxer manages records in, and no other.">
                    <input className="mono" value={cfg.zone ?? ''} placeholder="lab.example" onChange={(e) => setCfg({ zone: e.target.value.trim().toLowerCase() })} />
                  </Field>
                  <Extras type={type} config={draft.config} onChange={setCfg} skip={DNS_KEYS} />
                </div>
              </Card>
              <Card title="Records from the machines">
                <div className="form">
                  {!id ? (
                    <label className="check"><input type="checkbox" checked={everyMachine} onChange={(e) => setEveryMachine(e.target.checked)} /> A record for every machine, as a step of the job dns-records</label>
                  ) : machinesHere ? (
                    <label className="check"><input type="checkbox" checked={!!cfg.machines?.enabled} onChange={(e) => setCfg({ machines: { ...dnsDefaults().machines, ...cfg.machines, enabled: e.target.checked } })} /> One record per machine, pointing at its address</label>
                  ) : (
                    <p className="muted small">{detail?.machines_job
                      ? <>Set in the job <a href={`#/jobs/def/${detail.machines_job}`}>{detail.machines_job}</a>.</>
                      : <>None. They are added on the page of the <a href={`#/dns/${id}`}>DNS records</a> and become a step of a job.</>}</p>
                  )}
                  {cfg.machines?.enabled && <>
                    <HostPicker scope={cfg.machines.hosts ?? ALL} vms={vms} onChange={(hosts) => setCfg({ machines: { ...cfg.machines, hosts } })} />
                    <div className="row gap">
                      <Field label="Name pattern" hint={`web01 becomes ${(cfg.machines.pattern || '{name}.{zone}').replace('{name}', 'web01').replace('{zone}', cfg.zone || 'zone')}.`}>
                        <input className="mono" value={cfg.machines.pattern ?? ''} onChange={(e) => setCfg({ machines: { ...cfg.machines, pattern: e.target.value.trim() } })} />
                      </Field>
                      <Field label="TTL (s)" hint="Empty = the server’s default">
                        <input className="num" type="number" min={1} value={cfg.machines.ttl ?? ''} onChange={(e) => setCfg({ machines: { ...cfg.machines, ttl: e.target.value ? Number(e.target.value) : null } })} />
                      </Field>
                    </div>
                    <p className="muted small">A machine without a known address gets no record; the check says so. <DocsLink to="dnsMachines" /></p>
                  </>}
                </div>
              </Card>
            </div>
          )}
        </div>
        <div className="row gap center form-actions">
          {canWrite ? <>
            <button className="primary" disabled={!ready || saving || (!!id && !dirty)} onClick={save}>{saving ? 'Saving…' : id ? 'Save' : 'Connect'}</button>
            {id && <button className="danger" onClick={remove}>Remove</button>}
            {dirty && id && <span className="muted small">Unsaved changes. Check and Apply use the saved connection.</span>}
          </> : <ReadOnlyNote role={role} />}
        </div>
      </FormArea>
    </>
  )
}

const PORT_RE = /^tcp:\/\/(\[[^\]]*\]|[^:/]*):?(\d*)$/i
/** What is watched: a web address with the status it answers with, or a port. A port is stored as tcp://host:port. */
function WatchedAddress({ draft, set }: { draft: Integration; set: (patch: Partial<Integration>) => void }) {
  const [[host, port], setAt] = useState(() => { const m = PORT_RE.exec(draft.endpoint); return [m?.[1].replace(/^\[|\]$/g, '') ?? '', m?.[2] ?? ''] })
  const isPort = draft.endpoint.toLowerCase().startsWith('tcp://')
  const tcp = (h: string, p: string, more: Partial<Integration> = {}) => {
    const name = h.trim(), number = p.replace(/\D/g, '')
    setAt([name, number])
    set({ endpoint: `tcp://${name.includes(':') ? `[${name}]` : name}:${number}`, ...more })
  }
  // a port written as an address belongs into the two fields
  const web = (v: string) => {
    if (!v.toLowerCase().startsWith('tcp://')) return set({ endpoint: v })
    const m = PORT_RE.exec(v)
    tcp(m?.[1].replace(/^\[|\]$/g, '') ?? '', m?.[2] ?? '', { config: {} })
  }
  const status = draft.config.status as number | undefined
  return (
    <>
      <fieldset className="choices">
        <legend>What is it?</legend>
        <label className="check"><input type="radio" name="watched" checked={!isPort} onChange={() => set({ endpoint: '', config: {} })} /> <span>A web address</span></label>
        <label className="check"><input type="radio" name="watched" checked={isPort} onChange={() => tcp(host, port, { config: {} })} /> <span>A port, for example of an NFS server</span></label>
      </fieldset>
      {isPort ? (
        <div className="row gap">
          <Field label="Host" hint="A name or an IP address."><input className="mono" value={host} placeholder="nas.lab.example" onChange={(e) => tcp(e.target.value, port)} /></Field>
          <Field label="Port" hint="2049 NFS, 445 SMB, 22 SSH"><input className="mono" inputMode="numeric" value={port} placeholder="2049" onChange={(e) => tcp(host, e.target.value)} /></Field>
        </div>
      ) : <>
        <Field label="Web address" hint="With a path, if you like. A redirect counts as an answer.">
          <input className="mono" value={draft.endpoint} placeholder="https://photos.lab.example" onChange={(e) => web(e.target.value.trim())} />
        </Field>
        <Field label="Expected HTTP status" hint="Empty = any from 200 to 399. Behind a login often 401.">
          <input className="num" type="number" min={100} max={599} value={status ?? ''} onChange={(e) => set({ config: e.target.value ? { status: Number(e.target.value) } : {} })} />
        </Field>
      </>}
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
