import { useEffect, useState } from 'react'
import NeedsModule from '../components/NeedsModule'
import { api } from '../api'
import { Icon } from '../components/icons'
import { Badge, Card, ErrorBox, Led, Modal, type Tone } from '../components/ui'
import { useRole } from '../me'
import { go } from '../router'
import type { AnalysisContainer, AnalysisStack, HostAnalysis as Analysis, HostImport, HostOut } from '../types'
import { when } from './jobUtils'

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
const ctTone = (state: string): Tone => (state === 'running' ? 'ok' : state === 'exited' || state === 'created' ? 'off' : 'warn')
const toggled = (s: Set<string>, id: string) => { const n = new Set(s); if (!n.delete(id)) n.add(id); return n }

/**
 * What already runs on a host, and taking it into the spec. The analysis only ever starts from the button
 * here: opening the page shows the stored result of the last one.
 */
export default function HostAnalysis({ name, connected, saved, dirty, onImported }: {
  /** saved: ids of the modules in the saved spec; the stored analysis may be older than that */
  name: string; saved: string[]; connected: boolean; dirty: boolean; onImported: (o: HostOut) => void
}) {
  const [result, setData] = useState<Analysis | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [mods, setMods] = useState<Set<string>>(new Set())
  const [stacks, setStacks] = useState<Set<string>>(new Set())
  const [confirm, setConfirm] = useState(false)
  const [done, setDone] = useState<HostImport | null>(null)
  const { canWrite: everywhere, can } = useRole()
  const canWrite = can(name)
  // stacks are imported as modules that run through compose-app: without it in the workspace the import is locked
  const [composeApp, setComposeApp] = useState<boolean | null>(null)
  useEffect(() => { api.modules().then((m) => setComposeApp(m.some((x) => x.id === 'compose-app'))).catch(() => { /* unknown: the API decides */ }) }, [])

  const stored = () => api.hostAnalysis(name).then((a) => setData(a.analyzed === null ? null : a))
  useEffect(() => {
    let stop = false
    api.hostAnalysis(name).then((a) => { if (!stop) setData(a.analyzed === null ? null : a) }).catch((e) => { if (!stop) setError((e as Error).message) })
    return () => { stop = true }
  }, [name])

  const analyze = async () => {
    setBusy(true); setError(null); setDone(null); setMods(new Set()); setStacks(new Set())
    try { setData(await api.analyzeHost(name)) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const imported = (r: HostOut & { imported: HostImport }) => {
    const { imported: i, ...out } = r
    setConfirm(false); setDone(i); setMods(new Set()); setStacks(new Set())
    onImported(out)
    stored().catch((e) => setError((e as Error).message))
  }
  const run = async (action: 'check' | 'configure') => {
    setError(null)
    try { const j = await api.startJob(action, name); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const count = mods.size + stacks.size
  const needsCompose = stacks.size > 0 && composeApp === false
  // The stored result says what was in the spec back then; the saved host says what is now.
  const data = result && { ...result, modules: result.modules.map((m) => ({ ...m, in_spec: saved.includes(m.id) })), stacks: result.stacks.map((s) => ({ ...s, in_spec: saved.includes(s.module) })) }
  const pickable = !!data && (data.modules.some((m) => !m.in_spec) || data.stacks.some((s) => s.importable && !s.in_spec))
  const blocked = !connected ? 'Connect the host first' : undefined

  return (
    <Card className="host-card" title="Applications on this host" actions={<>
      {data && <span className="muted small">analysed {when(data.analyzed)}{data.by ? ` by ${data.by.replace(/^user:/, '')}` : ''}</span>}
      {canWrite && <button disabled={busy || !connected} title={blocked ?? 'Read installed packages, services and containers over SSH; changes nothing on the host'} onClick={analyze}>
        <Icon name="search" />{busy ? 'Analysing…' : data ? 'Analyse again' : 'Analyse applications'}</button>}
    </>}>
      <p className="muted small">Finds software that is already there and that Proxer has a module for, and Docker Compose stacks. It only reads, and it runs only when you press the button: adding, checking or updating a host never starts it.</p>
      {busy && <p role="status"><Led tone="busy" /> Reading the host. This can take up to a minute.</p>}
      <ErrorBox error={error} />
      {!connected && !data && <p className="muted small">Available once the connection check has worked.</p>}
      {done && (
        <div className="host-done" role="status">
          <span className="row gap center wrap"><Led tone="ok" /><strong>Written to the spec: {[...done.modules, ...done.stacks].join(', ') || 'nothing'}.</strong><span>Nothing has changed on {name} yet.</span></span>
          {done.secrets.length > 0 && <span className="small">Moved to the secret store: {done.secrets.map((s, i) => <span key={s}>{i > 0 && ', '}<a href={`#/secrets/${s}`}>{s}</a></span>)}</span>}
          <span className="small">Run a check next: it lists what each module would change. A module can replace an existing configuration, so set its inputs above until the check shows what you want, then configure.</span>
          {canWrite && <div className="row gap"><button className="primary" disabled={dirty} title={dirty ? 'Save your changes first' : undefined} onClick={() => run('check')}><Icon name="eye" />Run a check</button></div>}
        </div>
      )}
      {data && !busy && <>
        {data.error && <div className="error" role="alert"><Icon name="alert" /><span>{data.error}</span></div>}
        <h3>Software Proxer has a module for</h3>
        {data.modules.length === 0 ? <p className="muted small">None found.</p> : (
          <ul className="host-found">
            {data.modules.map((m) => (
              <li key={m.id}>
                <label className="check">
                  <input type="checkbox" disabled={!everywhere || m.in_spec} checked={m.in_spec || mods.has(m.id)} onChange={() => setMods((s) => toggled(s, m.id))} />
                  <strong>{m.name}</strong>
                </label>
                <span className="muted small grow">found: <span className="mono">{m.packages.join(', ')}</span></span>
                {m.in_spec ? <Badge tone="ok">in the spec</Badge> : <a className="small accent" href={`#/modules/${m.id}`}>what it does</a>}
              </li>
            ))}
          </ul>
        )}
        <h3>Docker Compose stacks</h3>
        {data.stacks.length > 0 && <NeedsModule id="compose-app" onInstalled={() => setComposeApp(true)}>An imported stack runs through the module compose-app.</NeedsModule>}
        {data.stacks.length === 0 ? <p className="muted small">None found.</p> : (
          <ul className="host-found">
            {data.stacks.map((s) => <StackRow key={s.name} s={s} canWrite={everywhere} picked={stacks.has(s.name)} onToggle={() => setStacks((x) => toggled(x, s.name))} />)}
          </ul>
        )}
        {everywhere && pickable && (
          <div className="host-import">
            {needsCompose
              ? <span className="warn-text small" id="import-locked">Stacks cannot be imported yet: the module <code>compose-app</code> is not in the workspace. Install it above, or untick the stacks.</span>
              : <span className="muted small">An import only writes the spec. Nothing changes on the host until you roll out its software.</span>}
            <button className="primary" disabled={!count || dirty || needsCompose} aria-describedby={needsCompose ? 'import-locked' : undefined}
              title={needsCompose ? 'Install the module compose-app first: imported stacks run through it' : dirty ? 'Save your changes first: the import adds to the saved host' : undefined} onClick={() => setConfirm(true)}>
              {count ? `Import ${[mods.size && plural(mods.size, 'module'), stacks.size && plural(stacks.size, 'stack')].filter(Boolean).join(' and ')}…` : 'Import…'}</button>
          </div>
        )}
        <Rest data={data} />
      </>}
      {confirm && <ImportDialog name={name} modules={[...mods]} stacks={data!.stacks.filter((s) => stacks.has(s.name))} onClose={() => setConfirm(false)} onDone={imported} />}
    </Card>
  )
}

function StackRow({ s, canWrite, picked, onToggle }: { s: AnalysisStack; canWrite: boolean; picked: boolean; onToggle: () => void }) {
  return (
    <li>
      <label className="check">
        <input type="checkbox" disabled={!canWrite || s.in_spec || !s.importable} checked={s.in_spec || picked} onChange={onToggle} />
        <strong>{s.name}</strong>
      </label>
      <div className="grow small stack-tight">
        <span className="muted mono host-path">{s.files.join(', ') || s.folder}</span>
        {s.services.map((c) => <Container key={c.name} c={c} />)}
        {!s.in_spec && s.importable && <span className="muted">becomes the module <code>{s.module}</code>{s.env_file && <>; its <code>.env</code> file goes to the secret store</>}</span>}
        {!s.in_spec && !s.importable && s.conflicts.length === 0 && <span className="muted">Imported before as the module <code>{s.module}</code>. Select it under Modules above to run it here again.</span>}
        {s.conflicts.map((c) => <span key={c} className={s.importable ? 'warn-text' : 'bad-text'}>{c}</span>)}
      </div>
      {s.in_spec ? <Badge tone="ok">in the spec</Badge> : !s.importable && <Badge tone="warn">cannot be imported</Badge>}
    </li>
  )
}

function Container({ c }: { c: AnalysisContainer }) {
  return <span className="row gap center wrap"><Led tone={ctTone(c.state)} label={c.state} /><span>{c.name}</span><span className="muted mono host-path">{c.image}</span>{c.state !== 'running' && <span className="muted">{c.state}</span>}</span>
}

/** What Proxer does not import: shown so nothing on the machine is a surprise. */
function Rest({ data }: { data: Analysis }) {
  if (!data.containers.length && !data.ports.length && !data.services.length) return null
  return (
    <details className="host-more">
      <summary>Also on this host: {[data.containers.length && plural(data.containers.length, 'single container'), data.ports.length && plural(data.ports.length, 'open port'), data.services.length && plural(data.services.length, 'service')].filter(Boolean).join(', ')}</summary>
      <div className="stack">
        <p className="muted small">For information. These are not imported.</p>
        {data.containers.length > 0 && <div className="stack-tight small"><div className="field-label">Containers outside a compose stack</div>{data.containers.map((c) => <Container key={c.name} c={c} />)}</div>}
        {data.ports.length > 0 && (
          <div>
            <div className="field-label">Open ports</div>
            <table className="table host-ports"><thead><tr><th>Port</th><th>Address</th><th>Process</th></tr></thead>
              <tbody>{data.ports.map((p) => <tr key={`${p.proto}/${p.address}/${p.port}`}><td className="mono small">{p.port}/{p.proto}</td><td className="mono small">{p.address}</td><td className="small">{p.process || '–'}</td></tr>)}</tbody></table>
          </div>
        )}
        {data.services.length > 0 && <div className="stack-tight"><div className="field-label">Enabled services</div><div className="chips small">{data.services.map((s) => <span key={s} className="chip">{s}</span>)}</div></div>}
      </div>
    </details>
  )
}

function ImportDialog({ name, modules, stacks, onClose, onDone }: {
  name: string; modules: string[]; stacks: AnalysisStack[]; onClose: () => void; onDone: (r: HostOut & { imported: HostImport }) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const start = async () => {
    setBusy(true); setError(null)
    // 409: something cannot be imported; nothing was written then, and the message says why
    try { onDone(await api.importHostApps(name, modules, stacks.map((s) => s.name))) } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal className="narrow" title={`Import into the spec of ${name}?`} onClose={onClose}>
      <ErrorBox error={error} />
      <div className="stack">
        {modules.length > 0 && <div><div className="field-label">Modules added to the host</div><div className="chips">{modules.map((m) => <span key={m} className="chip">{m}</span>)}</div></div>}
        {stacks.length > 0 && <div><div className="field-label">Stacks turned into modules of your own</div><div className="chips">{stacks.map((s) => <span key={s.name} className="chip">{s.name} → {s.module}</span>)}</div>
          <p className="muted small">{stacks.some((s) => s.env_file) && <>Each <code>.env</code> file goes to the secret store, not into git. </>}After the software is rolled out the stacks run from <code>/opt/stacks/&lt;name&gt;</code>; the old folders stay.</p></div>}
        <p><strong>This only writes the spec.</strong> Nothing changes on {name} until you roll out its software.</p>
        <div className="warn small" role="note">Run “Check software” before the first rollout. A module brings its own configuration and can replace the one that is on the machine now.</div>
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy} onClick={start}>{busy ? 'Importing…' : 'Import into the spec'}</button>
      </div>
    </Modal>
  )
}
