import { useEffect, useRef, useState } from 'react'
import { ask } from '../components/Confirm'
import { api } from '../api'
import { Icon } from '../components/icons'
import { Badge, Card, ErrorBox, Field, FormArea, Led, Modal, PageSkeleton } from '../components/ui'
import { instance, waitForRestart } from '../reconnect'
import { hasUnsavedChanges, reloadApp, useDirtyGuard } from '../router'
import type { OwnConfig, OwnConfigEntry, WebCertInfo } from '../types'

const PROXIES = 'PROXER_FORWARDED_ALLOW_IPS', FORMAT = 'PROXER_LOG_FORMAT', NAME = 'PROXER_GIT_NAME', EMAIL = 'PROXER_GIT_EMAIL'
const LABEL: Record<string, string> = {
  [PROXIES]: 'Trusted reverse proxies', [FORMAT]: 'Log format', [NAME]: 'Name', [EMAIL]: 'E-mail', certificate: 'Certificate of the web UI',
}
const day = (t: number) => new Date(t * 1000).toLocaleDateString()
const daysLeft = (t: number) => Math.floor((t * 1000 - Date.now()) / 86_400_000)

/** The configuration of the service in this container: /etc/proxer/proxer.env, the web UI's certificate, the restart. */
export default function Service() {
  const [c, setC] = useState<OwnConfig | null>(null)
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [replacing, setReplacing] = useState(false)
  const entry = (name: string) => c?.entries.find((e) => e.name === name)
  const changed = Object.fromEntries(Object.entries(draft).filter(([n, v]) => v.trim() !== entry(n)?.saved))
  const dirty = Object.keys(changed).length > 0
  useDirtyGuard(dirty)
  const load = () => api.ownConfig().then((r) => { setC(r); setError(null) }).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  const blocked = (c?.restart.runs ?? 0) > 0
  useEffect(() => {  // until the runs in the way are done; only this part, so nothing that is being edited or saved is touched
    if (!blocked) return
    const timer = window.setInterval(() => {
      if (!document.hidden) api.ownConfig().then((r) => setC((now) => now && { ...now, restart: r.restart })).catch(() => {})
    }, 5000)
    return () => window.clearInterval(timer)
  }, [blocked])
  if (!c) return error ? <ErrorBox error={error} /> : <PageSkeleton title="Proxer service" />

  const save = async () => {
    setBusy(true); setError(null)
    try {
      // the default is stored as no line at all, unless the value comes from outside of the file: then only a line wins over it
      setC(await api.saveOwnConfig(Object.fromEntries(Object.entries(changed).map(([n, v]) => {
        const e = entry(n)!, value = v.trim() || e.default
        return [n, value === e.default && e.source !== 'environment' ? null : value]
      }))))
      setDraft((d) => Object.fromEntries(Object.entries(d).filter(([n, v]) => v !== draft[n])))  // what was typed meanwhile stays
      setSaved(true)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const field = (name: string) => ({ value: draft[name] ?? entry(name)?.saved ?? '', set: (v: string) => { setSaved(false); setDraft((d) => ({ ...d, [name]: v })) } })
  const proxies = field(PROXIES), format = field(FORMAT), name = field(NAME), email = field(EMAIL)

  return (
    <>
      <header className="page-head">
        <div><h1>Proxer service</h1>
          <p>How the service in this container runs: <code>{c.file}</code>. It is not in git and only counts here. What Proxer does with your machines is under <a href="#/settings">Settings</a>.</p></div>
        <button className="primary" disabled={busy || !dirty || !c.writable} onClick={save}>{busy ? 'Saving…' : saved && !dirty ? <><Icon name="check" />Saved</> : 'Save'}</button>
      </header>
      <ErrorBox error={error} />
      {c.problem && <p className="status-line warn-text"><Led tone="warn" />{c.problem}</p>}
      <div className="stack">
        <RestartCard c={c} dirty={dirty} onBack={load} />
        <Card id="s-config" title="Configuration">
          <FormArea readOnly={!c.writable}><div className="form">
            <Field label={LABEL[PROXIES]} hint="Addresses or networks, separated by commas. Only they may tell Proxer who is really calling. Name your proxy here when Proxer is behind one.">
              <input value={proxies.value} spellCheck={false} placeholder={entry(PROXIES)?.default} onChange={(e) => proxies.set(e.target.value)} />
            </Field>
            <EntryNote e={entry(PROXIES)} />
            <Field label={LABEL[FORMAT]} hint="JSON is for a log collector (Loki, Vector).">
              <select value={format.value} onChange={(e) => format.set(e.target.value)}>
                <option value="text">Text, one line each</option>
                <option value="json">JSON, one object per line</option>
                {!['text', 'json'].includes(format.value) && <option value={format.value}>{format.value}</option>}
              </select>
            </Field>
            <EntryNote e={entry(FORMAT)} />
            <p className="muted small own-note">How much is logged is a setting of the workspace: <a href="#/settings/proxer">Log level</a>.</p>
            <div className="field">
              <span className="field-label">Author of Proxer's own commits</span>
              <span className="field-hint">For commits in the workspace that nobody in particular made. A change by an account carries the name of that account. Counts at once.</span>
              <div className="row gap own-pair">
                <Field label={LABEL[NAME]}><input value={name.value} maxLength={60} onChange={(e) => name.set(e.target.value)} /></Field>
                <Field label={LABEL[EMAIL]}><input value={email.value} spellCheck={false} onChange={(e) => email.set(e.target.value)} /></Field>
              </div>
            </div>
            <EntryNote e={entry(NAME)} />
            <EntryNote e={entry(EMAIL)} />
          </div></FormArea>
        </Card>
        {c.certificate && (
          <Card id="s-certificate" title={LABEL.certificate} actions={!c.certificate.problem && <button onClick={() => setReplacing(true)}>Replace…</button>}>
            {c.certificate.pending && <p className="small warn-text"><Led tone="warn" /> This one is saved. The one before it is in use until Proxer is restarted.</p>}
            {c.certificate.info ? <CertFacts info={c.certificate.info} /> : <p className="bad-text small">{c.certificate.file} cannot be read.</p>}
            {c.certificate.problem && <p className="muted small">{c.certificate.problem}</p>}
          </Card>
        )}
        <Facts c={c} />
      </div>
      {replacing && <ReplaceCertificate onClose={() => setReplacing(false)} onSaved={(r) => { setC(r); setReplacing(false) }} />}
    </>
  )
}

const SOURCE = { default: 'the default', file: 'set in proxer.env', installer: 'set by the installer', environment: 'set outside of proxer.env' }
function EntryNote({ e }: { e?: OwnConfigEntry }) {
  if (!e) return null
  return (
    <p className="muted small own-note"><code>{e.name}</code>: {SOURCE[e.source]}
      {e.pending && <span className="warn-text">. In use until the restart: <code>{e.value}</code></span>}</p>
  )
}

function CertFacts({ info }: { info: WebCertInfo }) {
  const left = daysLeft(info.not_after)
  return (
    <dl className="own-facts">
      <dt>Valid for</dt><dd>{info.names.join(', ') || info.subject}</dd>
      <dt>Expires</dt><dd>{day(info.not_after)} <Badge tone={left < 0 ? 'bad' : left < 30 ? 'warn' : 'ok'}>{left < 0 ? 'expired' : `in ${left} ${left === 1 ? 'day' : 'days'}`}</Badge></dd>
      <dt>Issued by</dt><dd>{info.self_signed ? 'itself (self-signed)' : info.issuer}</dd>
      <dt>SHA-256</dt><dd><code className="break">{info.sha256}</code></dd>
    </dl>
  )
}

const GROUPS = [['service', 'The service'], ['paths', 'Where things are'], ['secrets', 'Secrets']] as const
function Facts({ c }: { c: OwnConfig }) {
  return (
    <Card id="s-fixed" title="Only shown here">
      {GROUPS.map(([id, label]) => (
        <section key={id} className="own-group">
          <h3>{label}</h3>
          <dl className="own-facts">
            {c.facts.filter((f) => f.group === id).map((f) => (
              <div key={f.label} className="own-fact"><dt>{f.label}</dt>
                <dd>{id === 'paths' ? <code className="break">{f.value}</code> : f.value}
                  {(f.how || f.name) && <div className="muted small">{f.how} {f.name && <code>{f.name}</code>}</div>}</dd></div>
            ))}
          </dl>
        </section>
      ))}
      {c.others.length > 0 && <p className="muted small own-others">Also in <code>{c.file}</code>, added by hand: {c.others.map((n, i) => <span key={n}>{i > 0 && ', '}<code>{n}</code></span>)}. Their values are not shown.</p>}
    </Card>
  )
}

type Phase = 'idle' | 'stopping' | 'away' | 'back' | 'lost'
function RestartCard({ c, dirty, onBack }: { c: OwnConfig; dirty: boolean; onBack: () => void }) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [error, setError] = useState<string | null>(null)
  const { problem, runs } = c.restart
  const waiting = c.pending.map((n) => LABEL[n] ?? n)
  const going = phase === 'stopping' || phase === 'away'
  const restart = async () => {
    if (!await ask('Restart Proxer now? It is gone for a few seconds. Your machines and everybody\'s login stay as they are.', { action: 'Restart' })) return
    setError(null); setPhase('stopping')
    try {
      const before = await instance()
      await api.restartProxer()
      const back = await waitForRestart(before, { onAway: () => setPhase('away') })
      setPhase(back ? 'back' : 'lost')
      if (back) onBack()
    } catch (e) { setPhase('idle'); setError((e as Error).message); onBack() }
  }
  const newCert = c.certificate?.pending
  return (
    <Card id="s-restart" title="Restart"
      actions={<button disabled={going || !!problem || runs > 0 || dirty} onClick={restart}><Icon name="reboot" />{going ? 'Restarting…' : 'Restart Proxer'}</button>}>
      <ErrorBox error={error} />
      <div role="status">
        {phase === 'stopping' && <p className="small"><Led tone="busy" /> Proxer is stopping…</p>}
        {phase === 'away' && <p className="small"><Led tone="busy" /> Proxer is starting again. This page waits for it.</p>}
        {phase === 'back' && <p className="small ok-text"><Led tone="ok" /> Proxer is back.</p>}
        {phase === 'lost' && <p className="small bad-text"><Led tone="bad" /> Proxer has not answered for two minutes.{' '}
          {newCert ? 'With another certificate the browser may have to accept it first: load the page again. ' : ''}
          <button onClick={() => { if (!hasUnsavedChanges() || confirm('Discard what you have not saved?')) reloadApp() }}>Load the page again</button>
          <span className="muted"> In the container, <code>journalctl -u proxer -n 50</code> says why.</span></p>}
      </div>
      {!going && phase !== 'lost' && (
        <>
          {waiting.length > 0
            ? <p className="small warn-text"><Led tone="warn" /> Saved, but only in use after a restart: {waiting.join(', ')}.</p>
            : phase === 'idle' && <p className="muted small">Nothing waits for a restart.</p>}
          {problem ? <p className="muted small">Not possible from here: {problem}</p>
            : runs > 0 ? <p className="muted small">Not now: {runs} {runs === 1 ? 'run is' : 'runs are'} going or waiting. <a href="#/runs">Runs</a></p>
              : dirty && <p className="muted small">Save your changes first.</p>}
        </>
      )}
    </Card>
  )
}

function ReplaceCertificate({ onClose, onSaved }: { onClose: () => void; onSaved: (c: OwnConfig) => void }) {
  const [cert, setCert] = useState('')
  const [key, setKey] = useState('')
  const [found, setFound] = useState<{ info: WebCertInfo; warnings: string[] } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError(null)
    try { await work() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const pair = useRef(0)  // counts the edits: an answer about an earlier pair is dropped
  const edit = (set: (v: string) => void) => (v: string) => { pair.current++; set(v); setFound(null) }
  const check = async () => {
    const asked = pair.current
    try {
      const r = await api.checkWebCertificate(cert, key)
      if (asked === pair.current) setFound(r)
    } catch (e) { if (asked === pair.current) throw e }
  }
  const file = (set: (v: string) => void, label: string) => (
    <input type="file" aria-label={label} onChange={(e) => { const f = e.target.files?.[0]; if (f) f.text().then(edit(set)) }} />
  )
  return (
    <Modal title="Replace the certificate" onClose={onClose}>
      <div className="form">
        <p className="muted small">Proxer checks that both belong together before anything is saved, and keeps the present certificate. If it cannot start with the new one, it takes the present one again.</p>
        <Field label="Certificate (PEM), with its intermediate certificates">
          <textarea rows={3} className="mono" spellCheck={false} value={cert} placeholder="-----BEGIN CERTIFICATE-----" onChange={(e) => edit(setCert)(e.target.value)} />
        </Field>
        {file(setCert, 'Certificate from a file')}
        <Field label="Private key (PEM), without a password">
          <textarea rows={3} className="mono" spellCheck={false} autoComplete="off" value={key} placeholder="-----BEGIN PRIVATE KEY-----" onChange={(e) => edit(setKey)(e.target.value)} />
        </Field>
        {file(setKey, 'Private key from a file')}
        <ErrorBox error={error} />
        {found && (
          <>
            <CertFacts info={found.info} />
            {found.warnings.map((w) => <p key={w} className="small warn-text"><Led tone="warn" /> {w}</p>)}
          </>
        )}
        <div className="row gap modal-foot"><span className="grow" />
          <button onClick={onClose}>Cancel</button>
          {found
            ? <button className="primary" disabled={busy} onClick={() => run(async () => onSaved(await api.saveWebCertificate(cert, key)))}>{busy ? 'Saving…' : 'Replace the certificate'}</button>
            : <button className="primary" disabled={busy || !cert.trim() || !key.trim()} onClick={() => run(check)}>{busy ? 'Checking…' : 'Check'}</button>}
        </div>
      </div>
    </Modal>
  )
}
