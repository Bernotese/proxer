import { useEffect, useState } from 'react'
import { api } from '../api'
import { Icon } from '../components/icons'
import { Badge, Card, Empty, ErrorBox, Led } from '../components/ui'
import { useRole } from '../me'
import { go, takeFlash } from '../router'
import type { HostList, HostOut, Module, UpdateReport } from '../types'
import HostSupported from './HostSupported'
import { connectionState, factsLine } from './hostUtils'
import { when } from './jobUtils'
import { UpdateBadges } from './Updates'
import { DriftCard } from './VmList'

const STEPS: [string, string][] = [
  ['Add the host', 'Name, address and the login Proxer uses. This only writes the spec; nothing happens on the machine.'],
  ['Run the bootstrap package', 'Download it from the host’s page, unpack it on the machine and run it there. It sets up Proxer’s login and nothing else.'],
  ['Check the connection', 'Proxer logs in once and reads the system’s facts. From then on runs include the host.'],
]

/** Physical hosts: Linux machines Proxer did not build and reaches over SSH only. */
export default function Hosts() {
  const [data, setData] = useState<HostList | null>(null)
  const [mods, setMods] = useState<Record<string, Module>>({})
  const [updates, setUpdates] = useState<Record<string, UpdateReport>>({})
  const [checking, setChecking] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [flash] = useState(takeFlash)
  // the compact list of a narrow screen: which hosts show their details
  const [open, setOpen] = useState<Set<string>>(new Set())
  const toggle = (name: string) => setOpen((o) => { const n = new Set(o); if (!n.delete(name)) n.add(name); return n })
  const { canWrite } = useRole()

  const load = () => { api.hosts().then(setData).catch((e) => setError(e.message)) }
  useEffect(() => {
    load()
    api.modules().then((c) => setMods(Object.fromEntries(c.map((a) => [a.id, a])))).catch(() => {})
    api.updates().then((u) => setUpdates(u.vms)).catch(() => {})
  }, [])

  const run = async (action: 'configure' | 'check', name: string) => {
    setError(null)
    try { const j = await api.startJob(action, name); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const check = async (name: string) => {
    setError(null); setChecking(name)
    try {
      const out = await api.checkHost(name)
      setData((d) => d && { ...d, hosts: d.hosts.map((h) => (h.host.name === name ? out : h)) })
    } catch (e) { setError((e as Error).message) } finally { setChecking(null) }
  }

  /** The cells of one host: the table of a wide screen and the compact list of a narrow one show the same. */
  const parts = ({ host, connection: c, drift, modules_effective }: HostOut) => {
    const st = connectionState(c)
    const own = new Set(host.modules.map((m) => m.id))
    const extra = modules_effective.filter((m) => !own.has(m.id))
    return {
      st,
      name: <>
        <a href={`#/hosts/${host.name}`}><strong>{host.name}</strong></a>
        {!host.enabled && <Badge tone="off" title="Runs leave this host out">disabled</Badge>}
      </>,
      state: <span className={st.tone === 'bad' ? 'bad-text' : 'muted'} title={c.checked ? `checked ${when(c.checked)}` : undefined}>{st.text}</span>,
      about: <>
        {st.tone === 'bad' && c.error && <div className="muted">{c.error}</div>}
        {host.description && <div className="muted">{host.description}</div>}
        {host.tags.length > 0 && <div className="chips small">{host.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}</div>}
      </>,
      address: <>{host.address}{host.ssh_port !== 22 && <span className="muted"> port {host.ssh_port}</span>}</>,
      system: <>
        {c.facts ? <>{c.facts.os_name || c.facts.os_id}<div className="muted">{factsLine(c.facts)}</div></> : <span className="muted">unknown until the first check</span>}
        {c.note && <div className="warn-text">{c.note}</div>}
      </>,
      modules: (
        <div className="chips small">
          {host.modules.map((m) => <a key={m.id} className="chip" href={`#/modules/${m.id}`}>{mods[m.id]?.name ?? m.id}</a>)}
          {extra.length > 0 && <a className="chip" href="#/modules" title={`From the baseline: ${extra.map((m) => mods[m.id]?.name ?? m.id).join(', ')}`}>+{extra.length} baseline</a>}
          {modules_effective.length === 0 && <span className="muted small">none</span>}
        </div>
      ),
      checks: (
        <div className="stack-tight host-state">
          {drift > 0 && <Badge tone="drift" title="Differences between spec and reality, see Drift below">{drift} drift</Badge>}
          <UpdateBadges report={updates[host.name]} />
          {drift === 0 && !updates[host.name]?.checked && <span className="muted small">not checked</span>}
        </div>
      ),
      actions: (
        <div className="vm-actions">
          {canWrite && (c.connected && st.tone === 'ok'
            ? modules_effective.length > 0 && <>
                <button title="Check: report what the modules would change, without changing anything" onClick={() => run('check', host.name)}><Icon name="eye" />Check</button>
                <button title="Configure: run the modules on this host" onClick={() => run('configure', host.name)}><Icon name="wrench" />Configure</button>
              </>
            : <button disabled={checking !== null} title="Log in once and read the system’s facts; changes nothing on the host" onClick={() => check(host.name)}><Icon name="plug" />{checking === host.name ? 'Checking…' : 'Check connection'}</button>)}
          <button className="icon-btn" title={canWrite ? 'Edit' : 'Open'} aria-label={`${canWrite ? 'Edit' : 'Open'} ${host.name}`} onClick={() => go(`/hosts/${host.name}`)}><Icon name={canWrite ? 'edit' : 'eye'} /></button>
        </div>
      ),
    }
  }

  const row = (h: HostOut) => {
    const p = parts(h)
    return (
      <tr key={h.host.name}>
        <td>
          <span className="row gap center"><Led tone={p.st.tone} label={p.st.text} />{p.name}</span>
          <div className="small host-sub">{p.state}{p.about}</div>
        </td>
        <td className="mono small">{p.address}</td>
        <td className="small">{p.system}</td>
        <td>{p.modules}</td>
        <td>{p.checks}</td>
        <td>{p.actions}</td>
      </tr>
    )
  }

  /** A narrow screen: name, state and the actions at a glance, the rest behind "Details". */
  const item = (h: HostOut) => {
    const p = parts(h)
    const name = h.host.name
    const shown = open.has(name)
    return (
      <li key={name} className="host-item" aria-label={name}>
        <div className="host-item-head">
          <Led tone={p.st.tone} label={p.st.text} />
          <div className="host-item-id">
            <div className="host-item-name">{p.name}</div>
            <div className="small">{p.state}</div>
          </div>
          <button className="host-item-toggle" aria-expanded={shown} aria-controls={`host-details-${name}`} onClick={() => toggle(name)}>
            <Icon name={shown ? 'up' : 'down'} size={14} />Details<span className="sr-only"> of {name}</span>
          </button>
        </div>
        {p.actions}
        <dl className="host-item-details" id={`host-details-${name}`} hidden={!shown}>
          <div><dt>Address</dt><dd className="mono small">{p.address}</dd></div>
          <div><dt>System</dt><dd className="small">{p.system}</dd></div>
          <div><dt>Modules</dt><dd>{p.modules}</dd></div>
          <div><dt>State</dt><dd>{p.checks}</dd></div>
          {(h.host.description || h.host.tags.length > 0 || (p.st.tone === 'bad' && h.connection.error)) && <div><dt>About</dt><dd className="small host-item-about">{p.about}</dd></div>}
        </dl>
      </li>
    )
  }

  const add = canWrite && <button className="primary" onClick={() => go('/hosts/new')}><Icon name="plus" />New host</button>
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Hosts</h1>
          <p>Physical and other existing Linux machines, such as a Raspberry Pi or a thin client. Each is a file in <code>hosts/</code>. Proxer reaches them over SSH for modules and updates and has no control over their hardware.</p>
        </div>
        {data && data.hosts.length > 0 && <div className="row gap">{add}</div>}
      </header>
      <ErrorBox error={error} />
      {flash && <p className="warn" role="status"><Icon name="alert" size={14} /> <span>{flash}</span></p>}
      {!data && !error && <p className="muted">Loading…</p>}
      {data && Object.entries(data.broken).map(([file, why]) => <div key={file} className="error" role="alert"><Icon name="alert" /><span><code>{file}</code> does not load and is ignored: {why}</span></div>)}
      {data && (
        <div className="stack">
          {data.hosts.length === 0 ? (
            <Card>
              <Empty title="No hosts yet" action={add || undefined}>Bring a Linux machine that already runs under Proxer’s management in three steps:</Empty>
              <ol className="host-intro">
                {STEPS.map(([title, text], i) => (
                  <li key={title}><span className="ro-num">{i + 1}</span><div><strong>{title}</strong><div className="muted small">{text}</div></div></li>
                ))}
              </ol>
            </Card>
          ) : (
            <Card>
              <ul className="host-list" aria-label="Hosts">{data.hosts.map(item)}</ul>
              <div className="table-wrap host-wide"><table className="table host-table">
                <thead><tr><th>Host</th><th>Address</th><th>System</th><th>Modules</th><th>State</th><th /></tr></thead>
                <tbody>{data.hosts.map(row)}</tbody>
              </table></div>
            </Card>
          )}
          <DriftCard only={data.hosts.map((h) => h.host.name)} onChange={load} />
          <Card title="Supported systems"><HostSupported support={data.support} /></Card>
        </div>
      )}
    </>
  )
}
