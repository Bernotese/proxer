import { useEffect, useMemo, useState } from 'react'
import NeedsModule from '../components/NeedsModule'
import { seen } from '../answers'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { Badge, Card, Empty, ErrorBox, Field, FormArea, Led, ListInput, ReadOnlyNote, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { go, useDirtyGuard } from '../router'
import { useRole } from '../me'
import type { Certificate, CertificateOut, CertificateState, IntegrationOut, JobDefOut, SecretEnv } from '../types'
import { when } from './jobUtils'

const ID_RE = /^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?$/
const DOMAIN_RE = /^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$/
const blank = (): Certificate => ({
  id: '', description: '', domains: [], email: null, dns: '', secret: '', secret_env: 'default', key_type: 'ecdsa',
  staging: true, profile: null, server: null, server_ca: null, renew_days_before: 30, propagation_seconds: 10,
  propagation_check: true, enabled: true, deploy: null,
})
const STATE: Record<CertificateState, { tone: Tone | 'none'; word: string }> = {
  valid: { tone: 'ok', word: 'valid' },
  expiring: { tone: 'warn', word: 'expires soon' },
  expired: { tone: 'bad', word: 'expired' },
  failed: { tone: 'bad', word: 'failed' },
  never: { tone: 'none', word: 'never issued' },
}
const day = (t?: number | null) => (t ? new Date(t * 1000).toLocaleDateString() : '—')

export default function Certificates({ route }: { route: string[] }) {
  if (route[0]) return <Editor key={route[0]} id={route[0] === 'new' ? undefined : route[0]} />
  return <List />
}

function List() {
  const { canWrite, role } = useRole()
  const [rows, setRows] = useState(() => seen<{ certificates: CertificateOut[] }>('/api/certificates')?.certificates ?? null)
  const [broken, setBroken] = useState(() => seen<{ broken: Record<string, string> }>('/api/certificates')?.broken ?? {})
  const [error, setError] = useState<string | null>(null)
  const load = () => api.certificates().then((r) => { setRows(r.certificates); setBroken(r.broken); setError(null) }).catch((e) => setError(e.message))
  useEffect(() => {
    load()
    const t = window.setInterval(load, 15000)
    return () => window.clearInterval(t)
  }, [])
  const issue = async (c: CertificateOut, force: boolean) => {
    if (force && !confirm(`Renew ${c.id} now although it is not due? Let's Encrypt issues the same set of names at most 5 times a week${c.staging ? ' (staging: 30,000)' : ''}.`)) return
    try { const j = await api.startJob('certificate', c.id, force ? { force: true } : {}); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const renewDue = async () => {
    try { const j = await api.startJob('certificate', null); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const entries = (c: CertificateOut): MenuEntry[] => {
    const edit: MenuEntry = { label: canWrite ? 'Edit' : 'Open', icon: canWrite ? 'edit' : 'eye', href: `#/certificates/${encodeURIComponent(c.id)}` }
    if (!canWrite) return [edit]
    const again = !!c.status.not_after && c.status.state !== 'expired'
    return [edit, again
      ? { label: c.status.state === 'valid' ? 'Renew now…' : 'Renew now', icon: 'updates', note: 'Gets a new certificate, although this one still works.', onPick: () => issue(c, c.status.state === 'valid') }
      : { label: 'Issue now', icon: 'play', note: 'Runs Certbot for this certificate.', onPick: () => issue(c, false) }]
  }
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Certificates</h1>
          <p>Let's Encrypt certificates in <code>certificates/</code>. Certbot proves each name with a DNS record (DNS-01) through one of your <a href="#/integrations">DNS connections</a>; certificate, key and chain land in the <a href="#/secrets">secret store</a>, are renewed every night when due, and the <code>ssl</code> module puts them on machines.</p>
        </div>
        {canWrite ? (
          <div className="row gap">
            {!!rows?.length && <button title="What the nightly schedule does: renew every enabled certificate that is due" onClick={renewDue}>Renew what is due</button>}
            <button className="primary" onClick={() => go('/certificates/new')}><Icon name="plus" />New certificate</button>
          </div>
        ) : <ReadOnlyNote role={role} />}
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['certificates']} warn />
      {Object.entries(broken).map(([f, why]) => <p key={f} className="status-line warn-text"><Led tone="warn" /><code>{f}</code> does not load and is skipped: {why}</p>)}
      {rows && rows.length === 0 && (
        <Card>
          <Empty title="No certificates yet" action={canWrite ? <button className="primary" onClick={() => go('/certificates/new')}><Icon name="plus" />New certificate</button> : undefined}>
            A certificate names its domains (wildcards work), the DNS connection that can set the challenge record, and the secret that receives the result. Start with the staging switch on: it issues untrusted test certificates without touching the real rate limits.
          </Empty>
        </Card>
      )}
      {!!rows?.length && (
        <Card>
            <table className="table fold">
              <thead><tr><th>State</th><th>Certificate</th><th>Domains</th><th>Expires</th><th>Last run</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {rows.map((c) => {
                  const s = c.status
                  const st = STATE[s.state]
                  const issued = !!s.not_after
                  return (
                    <tr key={c.id}>
                      <td><span className="row gap center nowrap"><Led tone={st.tone} />{st.word}</span></td>
                      <td>
                        <a href={`#/certificates/${encodeURIComponent(c.id)}`}><b>{c.id}</b></a>
                        <div className="chips small cert-chips">
                          {c.staging && <Badge tone="warn" title="Let's Encrypt staging: browsers do not trust this certificate">staging</Badge>}
                          {!c.enabled && <Badge tone="off" title="The nightly renewal skips it">renewal off</Badge>}
                        </div>
                        <div className="small muted">secret <a href={`#/secrets/${c.secret_name}`}><code>{c.secret_name}</code></a></div>
                      </td>
                      <td className="mono small token fold-mid">{c.domains.map((d) => <div key={d}>{d}</div>)}</td>
                      <td className="small">{issued ? <>{day(s.not_after)}<div className="muted">{s.days_left! < 0 ? `${-s.days_left!} d ago` : `in ${s.days_left} d`}, {!c.enabled ? 'renewal off' : s.state === 'expiring' ? 'renewed by the next nightly run' : `renewed from ${day(s.next_renewal)}`}</div></> : <span className="muted">not issued</span>}</td>
                      <td className="small fold-wide">
                        {s.last_attempt
                          ? <><span className={s.result === 'failed' ? 'status-failed' : 'status-succeeded'}>{s.result}</span> {s.job ? <a href={`#/jobs/${s.job}`}>{when(s.last_attempt)}</a> : when(s.last_attempt)}</>
                          : <span className="muted">no run yet</span>}
                        {s.result === 'failed' && s.error && <div className="bad-text cert-error">{s.error}</div>}
                        {s.deploy_error && <div className="warn-text cert-error">{s.deploy_error}</div>}
                        {c.deploy && s.deploy_job && <div className="muted">rolled out by <a href={`#/jobs/${s.deploy_job}`}>{c.deploy}</a></div>}
                        {s.deploy_pending && <div className="muted">{s.deploy_pending} starts when the runner is free</div>}
                      </td>
                      <td className="fold-menu"><RowMenu of={c.id} entries={entries(c)} /></td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
        </Card>
      )}
    </>
  )
}

function Editor({ id }: { id?: string }) {
  const { canWrite, role } = useRole()
  const [cert, setCert] = useState<Certificate | null>(id ? null : blank())
  const [saved, setSaved] = useState<string>(id ? '' : JSON.stringify(blank()))
  const [status, setStatus] = useState<CertificateOut['status'] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [conns, setConns] = useState<IntegrationOut[] | null>(null)
  const [jobs, setJobs] = useState<JobDefOut[]>([])
  const [envs, setEnvs] = useState<SecretEnv[]>([])
  const [acmeEmail, setAcmeEmail] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (id) {
      api.certificate(id).then(({ status: s, secret_name: _n, ...c }) => { setCert(c); setSaved(JSON.stringify(c)); setStatus(s) })
        .catch((e) => setError(e.message))
    }
    api.integrations().then((r) => setConns(r.integrations)).catch(() => setConns([]))
    api.jobDefs().then((r) => setJobs(r.jobs)).catch(() => {})
    api.secretEnvs().then(setEnvs).catch(() => {})
    api.settings().then((s) => setAcmeEmail(s.acme_email ?? '')).catch(() => {})
  }, [id])
  const dirty = !!cert && JSON.stringify(cert) !== saved
  const leave = useDirtyGuard(dirty && canWrite)
  const txt = useMemo(() => (conns ?? []).filter((c) => c.enabled !== false && c.capabilities.includes('txt')), [conns])

  if (!cert) return <><header className="page-head"><div><h1>Certificate</h1></div></header><ErrorBox error={error} /></>
  const set = (patch: Partial<Certificate>) => setCert({ ...cert, ...patch })
  const badDomains = cert.domains.filter((d) => !DOMAIN_RE.test(d.toLowerCase().replace(/\.$/, '')))
  const idError = !id && cert.id && (!ID_RE.test(cert.id) || cert.id === 'new' || cert.id === 'edit') ? 'Lowercase letters, digits, dots and dashes.' : ''
  const serverError = cert.server && !/^https:\/\/[^\s/]+/.test(cert.server) ? 'The https:// URL of the ACME directory.' : ''
  const ready = !!cert.id && !idError && cert.domains.length > 0 && !badDomains.length && !!cert.dns && !serverError
  const usableEnvs = envs.filter((e) => e.jobs && e.id !== 'modules' && (e.level === 'write' || e.id === cert.secret_env))
  const target = cert.secret || `certs/${cert.id || '<id>'}`

  const save = async (thenIssue = false) => {
    setBusy(true); setError(null)
    try {
      const out = await api.saveCertificate({ ...cert, domains: cert.domains.map((d) => d.toLowerCase()) }, !id)
      const { status: s, secret_name: _n, ...c } = out
      setCert(c); setSaved(JSON.stringify(c)); setStatus(s)
      leave()
      if (thenIssue) { const j = await api.startJob('certificate', c.id); go(`/jobs/${j.id}`) } else if (!id) go(`/certificates/${encodeURIComponent(c.id)}`)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const remove = async () => {
    if (!id || !confirm(`Remove the certificate ${id}? It is no longer renewed. The secret ${target} stays in the secret store.`)) return
    try { await api.deleteCertificate(id); leave(); go('/certificates') } catch (e) { setError((e as Error).message) }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>{id ? `Certificate ${id}` : 'New certificate'}</h1>
          <p>{status?.not_after
            ? <>Valid until {day(status.not_after)}{status.issuer ? <>, issued by <span className="mono small">{status.issuer}</span></> : null}. Stored in <a href={`#/secrets/${target}`}><code>{target}</code></a>.</>
            : <>Nothing is issued when you save: use <b>Save & issue</b>, or <b>Issue now</b> on the list.</>} <a href="#/certificates">All certificates</a></p>
        </div>
        {canWrite ? (
          <div className="row gap">
            {id && <button className="danger" onClick={remove}><Icon name="trash" />Remove</button>}
            <button disabled={!ready || busy || (!dirty && !!id)} onClick={() => save(false)}>{dirty || !id ? 'Save & commit •' : 'Saved'}</button>
            <button className="primary" disabled={!ready || busy} title="Save, then run Certbot for this certificate" onClick={() => save(true)}><Icon name="play" />{dirty || !id ? 'Save & issue' : status?.not_after ? 'Check & renew if due' : 'Issue now'}</button>
          </div>
        ) : <ReadOnlyNote role={role} />}
      </header>
      <ErrorBox error={error} />
      {status?.result === 'failed' && status.error && <p className="status-line bad-text"><Led tone="bad" />Last attempt ({when(status.last_attempt)}) failed: {status.error}</p>}
      <FormArea readOnly={!canWrite}>
        <div className="split">
          <Card title="What">
            <div className="form">
              {!id && (
                <Field label="ID" hint={idError || 'Names the file certificates/<id>.yaml and, by default, the secret certs/<id>.'}>
                  <input className="mono" value={cert.id} placeholder="web" autoFocus onChange={(e) => set({ id: e.target.value.trim() })} />
                </Field>
              )}
              <Field label="Domains" hint={badDomains.length ? `Not a DNS name: ${badDomains.join(', ')}` : 'One per line. The first is the common name; *.example.org is a wildcard (it does not cover example.org itself, list both).'}>
                <ListInput rows={3} className="mono" value={cert.domains} placeholder={'example.org\n*.example.org'} onChange={(domains) => set({ domains })} />
              </Field>
              <Field label="DNS connection" hint={conns && !txt.length
                ? 'No connection that can set TXT records yet. Add one (e.g. Cloudflare or Technitium) under Settings > Connections.'
                : 'Sets the _acme-challenge TXT record for every name. The names must be in a zone this connection manages.'}>
                <select value={cert.dns} onChange={(e) => set({ dns: e.target.value })}>
                  <option value="">choose…</option>
                  {txt.map((c) => <option key={c.id} value={c.id}>{c.name || c.id}{c.label ? ` (${c.label})` : ''}</option>)}
                  {cert.dns && !txt.some((c) => c.id === cert.dns) && <option value={cert.dns}>{cert.dns} (not available)</option>}
                </select>
              </Field>
              <p className="muted small"><a href="#/integrations">Manage DNS connections</a></p>
              <Field label="Description"><input value={cert.description} onChange={(e) => set({ description: e.target.value })} /></Field>
            </div>
          </Card>
          <Card title="Certificate authority">
            <div className="form">
              <label className="check"><input type="checkbox" checked={cert.staging && !cert.server} disabled={!!cert.server} onChange={(e) => set({ staging: e.target.checked })} /> Use Let's Encrypt staging</label>
              <p className="muted small">{cert.server
                ? 'The certificates come from the ACME server named under Advanced; its limits and trust apply.'
                : cert.staging
                ? 'Test certificates that no browser trusts, with generous limits. Switch it off once a run succeeded: the next run then issues the real certificate.'
                : 'Real certificates. Limits: 5 per week for the same set of names, 50 per week per registered domain, 5 failed validations per name and hour.'}</p>
              <div className="row gap">
                <Field label="Key type" hint="ECDSA P-256 suits everything current; RSA 2048 for old clients.">
                  <div className="segmented">
                    {(['ecdsa', 'rsa'] as const).map((k) => <button key={k} type="button" className={cert.key_type === k ? 'active' : ''} aria-pressed={cert.key_type === k} onClick={() => set({ key_type: k })}>{k === 'ecdsa' ? 'ECDSA' : 'RSA'}</button>)}
                  </div>
                </Field>
                <Field label="Profile" hint="Lifetime and contents; the CA's default is 90 days today.">
                  <select value={cert.profile ?? ''} onChange={(e) => set({ profile: e.target.value || null })}>
                    <option value="">CA default</option>
                    <option value="classic">classic</option>
                    <option value="tlsserver">tlsserver (45 days)</option>
                    <option value="shortlived">shortlived (6 days)</option>
                    {cert.profile && !['classic', 'tlsserver', 'shortlived'].includes(cert.profile) && <option value={cert.profile}>{cert.profile}</option>}
                  </select>
                </Field>
              </div>
              <div className="row gap">
                <Field label="Renew days before expiry" hint="At most half the lifetime is used. Certbot renews earlier when the CA asks for it.">
                  <input type="number" min={1} max={365} value={cert.renew_days_before} onChange={(e) => set({ renew_days_before: Number(e.target.value) })} />
                </Field>
                <Field label="DNS wait (seconds)" hint="Minimum wait after the record is set; Proxer then checks the zone's name servers.">
                  <input type="number" min={0} max={3600} value={cert.propagation_seconds} onChange={(e) => set({ propagation_seconds: Number(e.target.value) })} />
                </Field>
              </div>
              <Field label="Account e-mail (optional)" hint="Sent to the CA with the account. Let's Encrypt no longer sends expiry mails.">
                <input type="email" value={cert.email ?? ''} placeholder={acmeEmail || 'none'} onChange={(e) => set({ email: e.target.value.trim() || null })} />
              </Field>
              <label className="check"><input type="checkbox" checked={cert.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Renew automatically (checked every night)</label>
              <details className="advanced" open={!!cert.server || !!cert.server_ca || !cert.propagation_check}>
                <summary>Advanced</summary>
                <div className="form">
                  <Field label="ACME server (optional)" hint={serverError || 'Directory URL of another ACME CA (step-ca, ZeroSSL, Buypass, a test server). Empty = Let’s Encrypt.'}>
                    <input className="mono" value={cert.server ?? ''} placeholder="https://ca.lab.example/acme/acme/directory"
                      onChange={(e) => { const server = e.target.value.trim() || null; set(server ? { server, staging: false } : { server, server_ca: null }) }} />
                  </Field>
                  {cert.server && (
                    <Field label="CA of the ACME server (optional)" hint="PEM certificate of the CA that signed the server’s own TLS certificate. Only for a private CA; a certificate, never a key.">
                      <textarea className="mono" rows={4} value={cert.server_ca ?? ''} placeholder="-----BEGIN CERTIFICATE-----" onChange={(e) => set({ server_ca: e.target.value || null })} />
                    </Field>
                  )}
                  <label className="check"><input type="checkbox" checked={cert.propagation_check} onChange={(e) => set({ propagation_check: e.target.checked })} /> After the DNS wait, ask the zone’s name servers until all have the record</label>
                  <p className="muted small">Proxer only waits when the name servers cannot be found from here (an internal zone). Switch it off when they answer differently here than for the CA (split-horizon DNS).</p>
                </div>
              </details>
            </div>
          </Card>
          <Card title="Where it goes">
            <div className="form">
              <div className="row gap">
                <Field label="Target secret" hint="Kind certificate: the value is the certificate, the fields private_key and chain hold the rest. Every renewal updates this entry.">
                  <input className="mono" value={cert.secret} placeholder={`certs/${cert.id || '<id>'}`} onChange={(e) => set({ secret: e.target.value.trim() })} />
                </Field>
                <Field label="Environment for a new entry" hint="Jobs must be allowed to use it.">
                  <select value={cert.secret_env} onChange={(e) => set({ secret_env: e.target.value })}>
                    {usableEnvs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
                    {!usableEnvs.some((e) => e.id === cert.secret_env) && <option value={cert.secret_env}>{cert.secret_env}</option>}
                  </select>
                </Field>
              </div>
              <Field label="After a renewal, run the job" hint="Starts only when the certificate changed, after the run that renewed it. Its run shows success or failure per machine.">
                <select value={cert.deploy ?? ''} onChange={(e) => set({ deploy: e.target.value || null })}>
                  <option value="">none</option>
                  {jobs.map((j) => <option key={j.job.id} value={j.job.id}>{j.job.name || j.job.id}</option>)}
                  {cert.deploy && !jobs.some((j) => j.job.id === cert.deploy) && <option value={cert.deploy}>{cert.deploy} (missing)</option>}
                </select>
              </Field>
            </div>
          </Card>
          <Card title="Use it on machines">
            <NeedsModule id="ssl">A certificate gets onto a machine through the module ssl.</NeedsModule>
            <p className="muted small">Add the module <a href="#/modules/ssl"><code>ssl</code></a> to a machine, the baseline or a step of the job above, with these inputs:</p>
            <pre className="code">{`certificate: \${secret:${target}}
private_key: \${secret:${target}#private_key}
chain: \${secret:${target}#chain}
reload: [nginx]`}</pre>
            <p className="muted small">It writes the full chain and the key (0600 by default) and reloads the listed services only when a file changed.</p>
          </Card>
        </div>
      </FormArea>
    </>
  )
}
