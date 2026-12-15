import { useState, type ReactNode } from 'react'
import { api } from '../api'
import { CopyCode } from '../components/CopyCode'
import { Icon } from '../components/icons'
import { Badge, Card, ErrorBox, Led } from '../components/ui'
import { useRole } from '../me'
import { go } from '../router'
import type { Host, HostOut, HostSupport, JobAction } from '../types'
import HostSupported from './HostSupported'
import { connectionState } from './hostUtils'
import { when } from './jobUtils'

/**
 * How a host gets under management: save, bootstrap, check connection. Shows the result of the last check,
 * the host key to compare, and the runs that make sense on a host. `out`: the host as saved, null while new.
 */
export default function HostConnectionPanel({ out, dirty, support, onChange }: {
  out: HostOut | null; dirty: boolean; support: HostSupport | null; onChange: (o: HostOut) => void
}) {
  const [busy, setBusy] = useState<'check' | 'bootstrap' | 'forget' | 'run' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const { canWrite } = useRole()
  const host = out?.host
  const c = out?.connection
  const st = c ? connectionState(c) : { tone: 'none' as const, text: 'not saved yet' }
  const connected = !!c?.connected
  const unsaved = dirty ? 'Save your changes first: this uses the saved address, port and user.' : undefined

  const act = async (what: NonNullable<typeof busy>, f: () => Promise<void>) => {
    setBusy(what); setError(null)
    try { await f() } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  const check = () => act('check', async () => onChange(await api.checkHost(host!.name)))
  const run = (action: JobAction) => act('run', async () => { const j = await api.startJob(action, host!.name); go(`/jobs/${j.id}`) })
  const forget = () => {
    if (!window.confirm(`Forget the host key of ${host!.name}?\n\nDo this after the machine was reinstalled. The next login trusts whatever key answers at ${host!.address}, so compare the fingerprint with the one the machine itself shows.\n\nThe host counts as not connected until the next successful check.`)) return
    void act('forget', async () => onChange(await api.forgetHostKey(host!.name)))
  }
  const download = () => act('bootstrap', async () => {
    const url = URL.createObjectURL(await api.hostBootstrap(host!.name))
    const a = document.createElement('a')
    a.href = url
    a.download = `proxer-bootstrap-${host!.name}.tar.gz`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 10000)
  })

  const checkButton = (primary: boolean) => canWrite && (
    <button className={primary ? 'primary' : undefined} disabled={!host || dirty || busy !== null} title={unsaved ?? 'Log in once and read the system’s facts; changes nothing on the host'} onClick={check}>
      <Icon name="plug" />{busy === 'check' ? 'Checking…' : 'Check connection'}
    </button>
  )
  const bootstrap = host
    ? <Bootstrap host={host} busy={busy === 'bootstrap'} dirty={unsaved} onDownload={download} />
    : <p className="muted small">Available once the host is saved: a small archive with a script that sets up Proxer’s login on the machine.</p>

  return (
    <Card className="host-card" title={<span className="row gap center"><Led tone={busy === 'check' ? 'busy' : st.tone} />Connection: {busy === 'check' ? 'checking…' : st.text}</span>}
      actions={c?.checked ? <span className="muted small">checked {when(c.checked)}</span> : undefined}>
      <ErrorBox error={error} />
      {c?.ok === false && c.error && (
        <div className="error" role="alert"><Icon name="alert" /><span>{c.error}{connected && c.last_ok ? <span className="muted"> · last worked {when(c.last_ok)}</span> : null}</span></div>
      )}
      {c?.note && <div className="warn small" role="note">{c.note}</div>}
      {connected ? (
        <div className="stack">
          <Facts out={out!} />
          {canWrite && (
            <div className="row gap wrap center">
              {checkButton(c?.ok === false)}
              <button disabled={dirty || busy !== null || !out!.modules_effective.length} title={unsaved ?? (out!.modules_effective.length ? 'Report what the modules would change, without changing anything' : 'No modules selected yet')} onClick={() => run('check')}><Icon name="eye" />Check modules</button>
              <button disabled={dirty || busy !== null || !out!.modules_effective.length} title={unsaved ?? (out!.modules_effective.length ? 'Run the modules on this host' : 'No modules selected yet')} onClick={() => run('configure')}><Icon name="wrench" />Configure</button>
              <button disabled={dirty || busy !== null} title={unsaved ?? 'Read pending updates and known vulnerabilities; changes nothing on the host'} onClick={() => run('updates')}><Icon name="updates" />Check for updates</button>
              {dirty && <span className="muted small">Save your changes to use these.</span>}
            </div>
          )}
          {!host!.enabled && <p className="muted small">The host is disabled: runs on all machines leave it out.</p>}
        </div>
      ) : (
        <ol className="host-steps">
          <Step n={1} done={!!host && !dirty} title="Save the host">
            <p className="muted small">{!host ? 'Fill in the name and the address, then press “Save & commit”. Nothing happens on the machine.' : dirty ? 'There are unsaved changes. The package and the check use the saved values.' : 'Saved in the spec.'}</p>
          </Step>
          <Step n={2} title="Run the bootstrap package on the host">{bootstrap}</Step>
          <Step n={3} title="Check the connection">
            <p className="muted small">Proxer logs in once as <code>{host?.user ?? 'proxer'}</code> and reads distribution, architecture and hardware. It changes nothing and looks at no application. Until this has worked once, runs leave the host alone.</p>
            {host && checkButton(!dirty)}
          </Step>
        </ol>
      )}
      {c && c.fingerprints.length > 0 && (
        <div className="host-keys">
          <div className="field-label">Host key Proxer remembers</div>
          {c.fingerprints.map((f) => <code key={f} className="small">{f}</code>)}
          <p className="muted small">Compare it with the fingerprints the bootstrap script prints at the end. If they differ, another machine is answering. To print it on the host again:</p>
          <CopyCode text="ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub" />
          {canWrite && <button className="danger" disabled={busy !== null} title="After the machine was reinstalled: trust its new key at the next login" onClick={forget}>Forget host key…</button>}
        </div>
      )}
      {connected && host && (
        <details className="host-more">
          <summary>Bootstrap package and how to take the login away</summary>
          {bootstrap}
        </details>
      )}
      {!connected && support && (
        <details className="host-more">
          <summary>Supported systems</summary>
          <HostSupported support={support} />
        </details>
      )}
    </Card>
  )
}

function Step({ n, done, title, children }: { n: number; done?: boolean; title: string; children: ReactNode }) {
  return (
    <li>
      <span className="ro-num" aria-hidden>{n}</span>
      <div className="host-step">
        <strong>{title}{done && <> <Badge tone="ok">done</Badge></>}</strong>
        {children}
      </div>
    </li>
  )
}

function Bootstrap({ host, busy, dirty, onDownload }: { host: Host; busy: boolean; dirty?: string; onDownload: () => void }) {
  const folder = `proxer-bootstrap-${host.name}`
  const target = host.address.includes(':') ? `[${host.address}]` : host.address
  return (
    <div className="stack tight">
      <p className="muted small">Contains a script, a README and Proxer’s public key, no secret. The script creates the user <code>{host.user}</code> with that key and passwordless sudo; it installs <code>openssh-server</code> and <code>sudo</code> only if they are missing.</p>
      <div><button disabled={busy || !!dirty} title={dirty} onClick={onDownload}><Icon name="download" />{busy ? 'Preparing…' : 'Download bootstrap package'}</button></div>
      <Cmd what="Copy it to the host, with a login you already have there (or use a USB stick)"><CopyCode text={`scp ${host.ssh_port !== 22 ? `-P ${host.ssh_port} ` : ''}${folder}.tar.gz YOUR-LOGIN@${target}:`} /></Cmd>
      <Cmd what="On the host: unpack it"><CopyCode text={`tar xzf ${folder}.tar.gz && cd ${folder}`} /></Cmd>
      <Cmd what="Show what it would do, without changing anything"><CopyCode text="sudo bash bootstrap.sh --check" /></Cmd>
      <Cmd what="Set up the login (running it again is safe)"><CopyCode text="sudo bash bootstrap.sh" /></Cmd>
      <Cmd what="To undo it later: take Proxer’s login away again"><CopyCode text="sudo bash bootstrap.sh --remove" /></Cmd>
    </div>
  )
}

function Cmd({ what, children }: { what: string; children: ReactNode }) {
  return <div className="host-cmd"><span className="small muted">{what}</span>{children}</div>
}

function Facts({ out }: { out: HostOut }) {
  const { host, connection: { facts: f } } = out
  if (!f) return null
  const rows: [string, string, boolean?][] = [
    ['System', f.os_name || `${f.os_id} ${f.os_version}`],
    ['Architecture', f.arch, true],
    ['Model', f.model || '–'],
    ['CPU / memory', `${f.cpus || '?'} CPU · ${f.memory_mb ? `${(f.memory_mb / 1024).toFixed(1)} GB` : '?'}`],
    ['Kernel', f.kernel, true],
    ['Host name', f.hostname, true],
    ['Login', `${host.user}@${host.address}${host.ssh_port !== 22 ? ` port ${host.ssh_port}` : ''}`, true],
    ...(f.virt && f.virt !== 'none' ? [['Virtualised', f.virt] as [string, string]] : []),
  ]
  return <dl className="facts host-facts">{rows.map(([k, v, mono]) => <div key={k}><dt>{k}</dt><dd>{mono ? <code>{v}</code> : v}</dd></div>)}</dl>
}
