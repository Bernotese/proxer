import { useEffect, useState } from 'react'
import { api } from '../api'
import { Card, ErrorBox, Field, FormArea, ListInput, ReadOnlyNote } from '../components/ui'
import { DataDisksEditor } from '../components/DiskLayout'
import { NotificationsCard } from '../components/NotificationsCard'
import { WebhookPicker } from '../components/WebhookPicker'
import { UpdateCard } from '../components/UpdateCard'
import { GitRemoteCard } from '../components/GitRemoteCard'
import { useDirtyGuard } from '../router'
import { useLastSave } from '../saveState'
import { Icon } from '../components/icons'
import type { ApiToken, Check, Connection, ImageOut, Info, Settings, TokenScope } from '../types'
import { useMe, useRole } from '../me'

const SECTIONS = [
  ['ready', 'Ready to deploy?'], ['proxmox', 'Proxmox connection'], ['defaults', 'Defaults'], ['engine', 'Engine'], ['alerts', 'Checks and alerts'], ['notifications', 'Notifications'], ['git', 'Git remote'],
  ['tokens', 'API tokens'], ['password', 'Your password'], ['templates', 'Static templates'], ['update', 'Proxer update'],
] as const

/** The settings belong to every machine: a limited account (access.py) only finds its own password here. */
export default function SettingsPage(props: { authEnabled: boolean; minPassword: number }) {
  const { limited } = useRole()
  if (!limited) return <AllSettings {...props} />
  return (
    <>
      <header className="page-head"><div><h1>Settings</h1><p>Your account. The settings of Proxer are kept by somebody with access to every machine.</p></div></header>
      <PasswordCard admin={false} minPassword={props.minPassword} onTokensRevoked={() => {}} />
    </>
  )
}

function AllSettings({ authEnabled, minPassword = 8 }: { authEnabled: boolean; minPassword?: number }) {
  const [s, setS] = useState<Settings | null>(null)
  const [info, setInfo] = useState<Info | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const lastSave = useLastSave()
  const [newKey, setNewKey] = useState('')
  const [check, setCheck] = useState<string | null>(null)
  const [conn, setConn] = useState<Connection | null>(null)
  const [hooks, setHooks] = useState<{ name: string; description: string }[]>([])
  const [images, setImages] = useState<ImageOut[] | null>(null)  // null: not loaded (yet)
  const [savedEpoch, setSavedEpoch] = useState(0)  // bumped by a save: the git remote card reads its status again
  const [tokensEpoch, setTokensEpoch] = useState(0)  // bumped when tokens change elsewhere: remounts the token list
  const { me, role } = useRole()
  const admin = !authEnabled || !!me?.admin
  const [dirty, setDirty] = useState(false)
  useDirtyGuard(dirty && admin)
  const testConnection = async () => {
    setCheck('Checking…')
    try {
      const r = await api.checkProxmox()
      setCheck(r.ok ? `Connected: Proxmox VE ${r.version}` : `Failed: ${r.error}`)
    } catch (e) { setCheck(`Failed: ${(e as Error).message}`) }
  }

  const loadHooks = () => api.webhooks().then(setHooks).catch(() => {})
  useEffect(() => {
    api.settings().then(setS).catch((e) => setError(e.message))
    api.info().then(setInfo).catch(() => {})
    api.connection().then(setConn).catch(() => {})
    loadHooks()
    api.images().then((r) => setImages(r.images)).catch(() => setImages(null))
  }, [])
  if (!s) return <ErrorBox error={error} />

  const set = (patch: Partial<Settings>) => { setSaved(false); setDirty(true); setS({ ...s, ...patch }) }
  const save = async () => {
    setError(null)
    try { setS(await api.saveSettings(s)); setSaved(true); setDirty(false); setSavedEpoch((n) => n + 1) } catch (e) { setError((e as Error).message) }
  }
  const setTpl = (key: string, patch: Partial<Settings['templates'][string]>) =>
    set({ templates: { ...s.templates, [key]: { ...s.templates[key], ...patch } } })

  return (
    <>
      <header className="page-head">
        <div><h1>Settings</h1><p>Stored in <code>proxer.yaml</code> in the workspace. Saving makes a commit.</p></div>
        {admin
          ? <button className="primary" onClick={save}>{saved && lastSave?.pending ? 'Saved locally' : saved ? <><Icon name="check" />Saved</> : dirty ? 'Save & commit •' : 'Save & commit'}</button>
          : <ReadOnlyNote role={role} what="only admins change settings" />}
      </header>
      <ErrorBox error={error} />
      <div className="settings-grid">
      <nav className="settings-toc" aria-label="Settings sections">
        {SECTIONS.filter(([id]) => (authEnabled || id !== 'password') && (admin || id !== 'tokens')).map(([id, label]) => <a key={id} href={`#/settings`} onClick={(e) => { e.preventDefault(); document.getElementById(`s-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }}>{label}</a>)}
      </nav>
      <div className="stack">
        <ReadinessCard />
        <Card id="s-proxmox" title="Proxmox connection" actions={<button onClick={testConnection} title="Uses the saved settings">Test connection</button>}>
          <FormArea readOnly={!admin}><div className="form">
            <Field label="API endpoint" hint={conn?.pinned_endpoint ? `The API token is bound to ${conn.pinned_endpoint}. To move to another Proxmox, run "proxer trust --endpoint URL" in the container.` : undefined}>
              <input value={s.proxmox_endpoint} readOnly={!!conn?.pinned_endpoint} onChange={(e) => set({ proxmox_endpoint: e.target.value })} />
            </Field>
            {conn?.tls === 'ca'
              ? <p className="ok-text small">The certificate is verified against <code>{conn.ca_file}</code>.</p>
              : <>
                <label className="check"><input type="checkbox" checked={s.proxmox_insecure} onChange={(e) => set({ proxmox_insecure: e.target.checked })} /> Skip certificate verification</label>
                {s.proxmox_insecure && <p className="bad-text small">TLS verification is off: anyone on the network path can read the API token. Run <code>proxer trust</code> in the container to pin the Proxmox certificate.</p>}
              </>}
            <p className="muted small">
              The API token is never stored in the repo. Put <code>PROXMOX_VE_API_TOKEN=proxer@pve!proxer=…</code> in{' '}
              <code>{info?.secrets_file ?? '/etc/proxer/secrets.env'}</code>{' '}
              {info && (info.secrets_present ? <span className="ok-text">(found)</span> : <span className="bad-text">(missing)</span>)}
            </p>
            {check && <p className={check.startsWith('Connected') ? 'ok-text small' : check.startsWith('Failed') ? 'bad-text small' : 'muted small'}>{check}</p>}
          </div></FormArea>
        </Card>
        <Card id="s-defaults" title="Defaults">
          <FormArea readOnly={!admin}><div className="form">
            <div className="row gap">
              <Field label="Node"><input value={s.default_node} onChange={(e) => set({ default_node: e.target.value })} /></Field>
              <Field label="Storage"><input value={s.default_storage} onChange={(e) => set({ default_storage: e.target.value })} /></Field>
              <Field label="Bridge"><input value={s.default_bridge} onChange={(e) => set({ default_bridge: e.target.value })} /></Field>
            </div>
            <Field label="Default image" hint="A new machine starts with this image; a spec file or API request without an image uses it. Existing machines keep theirs.">
              <select value={s.default_image} onChange={(e) => set({ default_image: e.target.value })}>
                <option value="">none (each machine picks its own)</option>
                {(images ?? []).map((i) => <option key={i.id} value={i.id}>{i.name}{i.versions.length ? '' : ' (not built yet)'}</option>)}
                {Object.entries(s.templates).map(([k, t]) => <option key={`t:${k}`} value={k}>{t.label || k} (static #{t.vmid})</option>)}
                {s.default_image && !(images ?? []).some((i) => i.id === s.default_image) && !(s.default_image in s.templates) && <option value={s.default_image}>{s.default_image}{images ? ' (unknown)' : ''}</option>}
              </select>
            </Field>
            <div className="field">
              <span className="field-label">Default disk layout</span>
              <span className="field-hint">
                What a new machine starts with: the size of its boot disk and its data disks with partitions, file systems and mount points.
                Each machine can change it for itself (Basics → Data disks). Machines that exist keep the layout they have.
              </span>
              <div className="row gap">
                <Field label="Boot disk (GB)" hint="The root file system; it keeps the partitions of the image and grows with this size.">
                  <input type="number" min={1} max={65536} value={s.default_layout.root_gb || ''} onChange={(e) => set({ default_layout: { ...s.default_layout, root_gb: Number(e.target.value) } })} />
                </Field>
              </div>
              <DataDisksEditor disks={s.default_layout.disks} onChange={(disks) => set({ default_layout: { ...s.default_layout, disks } })} defaultStorage={s.default_storage} />
            </div>
            <Field label="SSH user" hint="Default login user created on new machines.">
              <input value={s.ssh_user} onChange={(e) => set({ ssh_user: e.target.value })} />
            </Field>
            <Field label="Default SSH public keys" hint="One per line. Used when a machine has no keys of its own. Proxer's own key (below) is always added so it can configure the guest.">
              <ListInput rows={3} value={s.default_ssh_keys} onChange={(default_ssh_keys) => set({ default_ssh_keys })} />
            </Field>
            <Field label="ACME account e-mail (optional)" hint="Contact for Let's Encrypt accounts of certificates that name none. Let's Encrypt no longer sends expiry mails.">
              <input type="email" value={s.acme_email ?? ''} placeholder="none" onChange={(e) => set({ acme_email: e.target.value.trim() || null })} />
            </Field>
            {info?.ssh_public_key && (
              <p className="muted small">Proxer's SSH key: <code className="break">{info.ssh_public_key}</code></p>
            )}
          </div></FormArea>
        </Card>
        <Card id="s-engine" title="Engine">
          <FormArea readOnly={!admin}><div className="form">
            <div className="row gap">
              <Field label="Proxer storage" hint="Directory storage on the host with content snippets + import"><input value={s.proxer_storage} onChange={(e) => set({ proxer_storage: e.target.value })} /></Field>
              <Field label="Mounted in the container at" hint="Set by the installer"><input value={s.storage_mount} readOnly /></Field>
              <Field label="Proxmox pool" hint="New VMs and templates go here; Proxer's role is granted on it"><input value={s.proxmox_pool ?? ''} placeholder="none" onChange={(e) => set({ proxmox_pool: e.target.value || null })} /></Field>
            </div>
            <div className="row gap">
              <Field label="Template VM IDs from"><input type="number" value={s.template_vmid_min} onChange={(e) => set({ template_vmid_min: Number(e.target.value) })} /></Field>
              <Field label="to"><input type="number" value={s.template_vmid_max} onChange={(e) => set({ template_vmid_max: Number(e.target.value) })} /></Field>
              <Field label="Drift check every (min)" hint="0 = off"><input type="number" min={0} value={s.drift_interval_min} onChange={(e) => set({ drift_interval_min: Number(e.target.value) })} /></Field>
              <Field label="Service checks every (min)" hint="Do the services answer? 0 = only in runs"><input type="number" min={0} max={1440} value={s.service_check_interval_min} onChange={(e) => set({ service_check_interval_min: Number(e.target.value) })} /></Field>
            </div>
            <div className="row gap">
              <Field label="Backup before a VM is replaced" hint="A replace deletes the VM with its disks. Proxer looks for its newest backup on Proxmox's backup storages; if they cannot be read, the answer is “unknown”.">
                <select value={s.replace_backup} onChange={(e) => set({ replace_backup: e.target.value as Settings['replace_backup'] })}>
                  <option value="warn">Show the last backup and warn</option>
                  <option value="block">Do not replace without a current backup</option>
                  <option value="off">Do not check</option>
                </select>
              </Field>
              {s.replace_backup !== 'off' && <Field label="Current means at most (hours)"><input type="number" min={1} max={8760} value={s.replace_backup_max_age_hours} onChange={(e) => set({ replace_backup_max_age_hours: Number(e.target.value) })} /></Field>}
            </div>
            <Field label="Public URL" hint="How people reach Proxer, e.g. https://proxer.lab:8443. Used for links in notifications."><input value={s.public_url ?? ''} placeholder="https://proxer.lab:8443" onChange={(e) => set({ public_url: e.target.value || null })} /></Field>
            <Field label="Log level" hint="How much Proxer writes to its log (System log page, journalctl -u proxer). Debug adds every request, Proxmox call and SSH run; applies when you save.">
              <select value={s.log_level ?? ''} onChange={(e) => set({ log_level: (e.target.value || null) as Settings['log_level'] })}>
                <option value="">default (info, or PROXER_LOG_LEVEL)</option>
                <option value="debug">debug</option>
                <option value="info">info</option>
                <option value="warning">warning</option>
                <option value="error">error</option>
              </select>
            </Field>
          </div></FormArea>
        </Card>
        <Card id="s-alerts" title="Checks and alerts">
          <FormArea readOnly={!admin}><div className="form">
            <p className="muted small">Proxer can check every running machine for pending updates and known vulnerabilities by itself, and tell you on Discord when a check finds something the last one did not.</p>
            <div className="row gap">
              <Field label="Check updates and vulnerabilities" hint="Runs as an updates job; shown under Schedules">
                <select value={s.updates_interval_hours} onChange={(e) => set({ updates_interval_hours: Number(e.target.value) })}>
                  {[...new Set([0, 1, 6, 12, 24, 48, 168, s.updates_interval_hours])].sort((a, b) => a - b).map((h) =>
                    <option key={h} value={h}>{h === 0 ? 'only by hand or in a job' : h === 24 ? 'every day' : h === 168 ? 'every week' : `every ${h} h`}</option>)}
                </select>
              </Field>
            </div>
            <WebhookPicker kind="discord" label="Discord webhook for new findings" empty="no alerts" hint="Only for this. A channel under Notifications can report new findings too." suggest="alerts"
              value={s.alerts.discord_webhook_secret ?? ''} hooks={hooks.map((h) => h.name)} onStored={loadHooks} onChange={(name) => set({ alerts: { ...s.alerts, discord_webhook_secret: name || null } })} />
            <div className="row gap">
              <Field label="Alert from severity">
                <select value={s.alerts.min_severity} onChange={(e) => set({ alerts: { ...s.alerts, min_severity: e.target.value as Settings['alerts']['min_severity'] } })}>
                  <option value="critical">critical only</option>
                  <option value="high">high and critical</option>
                  <option value="medium">medium and worse</option>
                  <option value="low">low and worse</option>
                </select>
              </Field>
              <Field label="Mention" hint="@here, @everyone, <@user id> or <@&role id>"><input value={s.alerts.mention ?? ''} placeholder="nobody" onChange={(e) => set({ alerts: { ...s.alerts, mention: e.target.value || null } })} /></Field>
            </div>
          </div></FormArea>
        </Card>
        <NotificationsCard channels={s.notifications} hooks={hooks.map((h) => h.name)} publicUrl={s.public_url} admin={admin} onHook={loadHooks} onChange={(notifications) => set({ notifications })} />
        <GitRemoteCard remote={s.git_remote} admin={admin} savedEpoch={savedEpoch} onChange={(git_remote) => set({ git_remote })} />
        {admin && <TokensCard key={tokensEpoch} />}
        {authEnabled && <PasswordCard admin={admin} minPassword={minPassword} onTokensRevoked={() => setTokensEpoch((n) => n + 1)} />}
        <Card id="s-templates" title="Static templates" actions={<span className="muted small">existing cloud-init templates; usually you build images instead</span>}>
          <FormArea readOnly={!admin}>
          <div className="table-wrap"><table className="table">
            <thead><tr><th>Key</th><th>Label</th><th>VM ID</th><th>Node</th><th /></tr></thead>
            <tbody>
              {Object.entries(s.templates).map(([k, t]) => (
                <tr key={k}>
                  <td><code>{k}</code></td>
                  <td><input value={t.label} onChange={(e) => setTpl(k, { label: e.target.value })} /></td>
                  <td><input className="num" type="number" value={t.vmid} onChange={(e) => setTpl(k, { vmid: Number(e.target.value) })} /></td>
                  <td><input value={t.node ?? ''} placeholder={s.default_node} onChange={(e) => setTpl(k, { node: e.target.value || null })} /></td>
                  <td><button onClick={() => { const { [k]: _, ...rest } = s.templates; set({ templates: rest }) }}>Remove</button></td>
                </tr>
              ))}
            </tbody>
          </table></div>
          <div className="row gap" style={{ marginTop: 12 }}>
            <input placeholder="new-template-key" value={newKey} onChange={(e) => setNewKey(e.target.value.toLowerCase())} />
            <button disabled={!newKey || newKey in s.templates} onClick={() => { setTpl(newKey, { label: newKey, vmid: 9000 }); setNewKey('') }}>Add template</button>
          </div>
          </FormArea>
        </Card>
        <UpdateCard />
      </div>
      </div>
    </>
  )
}

function TokensCard() {
  const [tokens, setTokens] = useState<ApiToken[]>([])
  const [name, setName] = useState('')
  const [scope, setScope] = useState<TokenScope>('write')
  const [days, setDays] = useState('')
  const [created, setCreated] = useState<{ name: string; token: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = () => api.tokens().then(setTokens).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  const create = async () => {
    setError(null)
    try { setCreated(await api.createToken(name, scope, days ? Number(days) : null)); setName(''); setDays(''); load() } catch (e) { setError((e as Error).message) }
  }
  const revoke = async (n: string) => {
    if (!confirm(`Revoke token ${n}? Scripts using it stop working.`)) return
    try { await api.revokeToken(n); if (created?.name === n) setCreated(null); load() } catch (e) { setError((e as Error).message) }
  }
  return (
    <Card id="s-tokens" title="API tokens" actions={<a className="small" href="/api/docs" target="_blank" rel="noreferrer">API docs</a>}>
      <ErrorBox error={error} />
      <p className="muted small">For scripts, the CLI and AI agents: <code>Authorization: Bearer &lt;token&gt;</code>. Everything the UI does works through the API.
        Scopes: <strong>read</strong> only looks, <strong>write</strong> can change and deploy but not touch tokens or settings, <strong>admin</strong> can do everything,
        <strong>secrets</strong> reaches only the secret store. Which secrets a token that is not admin may list, read or write is set per environment on the <a href="#/secrets">Secrets</a> page.</p>
      <p className="muted small">AI agents can also use Proxer as an <strong>MCP server</strong> at <code>{window.location.origin}/api/mcp</code> with the same token, e.g. <code>claude mcp add --transport http proxer {window.location.origin}/api/mcp --header &quot;Authorization: Bearer &lt;token&gt;&quot;</code>. The token's scope decides which tools it gets.</p>
      {created && (
        <div className="warn small token-secret"><span>Token <strong>{created.name}</strong> is shown only once. Copy it now:</span><code className="break">{created.token}</code></div>
      )}
      {tokens.map((t) => (
        <div key={t.name} className="list-row">
          <span><code>{t.name}</code> <span className="chip tag">{t.scope}</span>{' '}
            {t.scope !== 'admin' && (t.envs?.length
              ? t.envs.map((g) => <span key={g.env} className="chip" title={`${g.level} in ${g.name}`}><Icon name="key" size={12} />{g.name}: {g.level}</span>)
              : <span className="muted small">no secrets · </span>)}
            {' '}<span className="muted small">created {new Date(t.created * 1000).toLocaleDateString()} · {t.expires ? `expires ${new Date(t.expires * 1000).toLocaleDateString()}` : 'no expiry'} · {t.last_used ? `last used ${new Date(t.last_used * 1000).toLocaleString()}` : 'never used'}</span></span>
          <button onClick={() => revoke(t.name)}>Revoke</button>
        </div>
      ))}
      <div className="row gap" style={{ marginTop: 12 }}>
        <input placeholder="token name, e.g. laptop-cli" value={name} onChange={(e) => setName(e.target.value)} />
        <select style={{ width: 130, flex: "0 0 auto" }} value={scope} onChange={(e) => setScope(e.target.value as TokenScope)} title="What the token may do">
          <option value="read">read</option><option value="write">write</option><option value="admin">admin</option><option value="secrets">secrets only</option>
        </select>
        <input className="num" type="number" min={1} placeholder="days" title="Expires after this many days (empty = never)" value={days} onChange={(e) => setDays(e.target.value)} />
        <button disabled={!name} onClick={create}>Create token</button>
      </div>
    </Card>
  )
}

/** Preflight checks from /api/doctor: is everything in place for a first deploy? */
function ReadinessCard() {
  const [checks, setChecks] = useState<Check[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = async () => {
    setBusy(true); setError(null)
    try { setChecks(await api.doctor()) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  useEffect(() => { api.doctor().then(setChecks).catch((e) => setError(e.message)) }, [])
  const failed = checks?.filter((c) => !c.ok && !c.warn_only).length ?? 0
  return (
    <Card id="s-ready" title="Ready to deploy?" actions={<button onClick={load} disabled={busy}>{busy ? 'Checking…' : 'Check again'}</button>}>
      <ErrorBox error={error} />
      {checks && (
        <>
          <p className={failed ? 'bad-text small' : 'ok-text small'}>
            {failed ? `${failed} check${failed > 1 ? 's' : ''} failed. Fix these before the first deploy.` : 'Everything needed for a deploy is in place.'}
          </p>
          <ul className="checks">
            {checks.map((c) => (
              <li key={c.id} className={c.ok ? 'ok' : c.warn_only ? 'warn-item' : 'bad'}>
                <span className="mark" aria-label={c.ok ? 'ok' : c.warn_only ? 'warning' : 'failed'}>{c.ok ? '✔' : c.warn_only ? '!' : '✘'}</span>
                <div>
                  <div>{c.label}{c.detail && <span className="muted">: {c.detail}</span>}</div>
                  {!c.ok && c.hint && <div className="muted small">{c.hint}</div>}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  )
}

function PasswordCard({ admin, minPassword, onTokensRevoked }: { admin: boolean; minPassword: number; onTokensRevoked: () => void }) {
  const me = useMe()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [repeat, setRepeat] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const [revoke, setRevoke] = useState(false)

  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    setDone(null)
    if (next !== repeat) { setError('The new passwords do not match.'); return }
    try {
      const r = await api.changePassword(current, next, revoke)
      setCurrent(''); setNext(''); setRepeat('')
      if (revoke) onTokensRevoked()
      setDone(`Changed. Your other sessions are now logged out${me?.owner ? ' (and, for the owner account, everyone else too)' : ''}.${revoke ? ` ${r.tokens_revoked ?? 0} API token(s) revoked; the CLI's own token is kept.` : ''}`)
    } catch (err) { setError((err as Error).message) }
  }

  if (me?.sso) return <Card id="s-password" title={`Your login (${me.name})`}><p className="muted small">You log in through the login provider: your password and your groups are kept there. Logging out here ends the session in Proxer, not the one at the provider.</p></Card>
  return (
    <Card id="s-password" title={`Your password${me ? ` (${me.name})` : ''}`}>
      <form className="form" onSubmit={save}>
        <ErrorBox error={error} />
        <Field label="Current password"><input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} /></Field>
        <div className="row gap">
          <Field label="New password" hint={`At least ${minPassword} characters.`}><input type="password" autoComplete="new-password" minLength={minPassword} value={next} onChange={(e) => setNext(e.target.value)} /></Field>
          <Field label="Repeat new password"><input type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} /></Field>
        </div>
        {admin && <label className="check"><input type="checkbox" checked={revoke} onChange={(e) => setRevoke(e.target.checked)} /> Also revoke all API tokens (the CLI's own token is kept)</label>}
        <div className="row gap center">
          <button type="submit" disabled={!current || !next || !repeat}>Change password</button>
          {done && <span className="ok-text small" role="status">{done}</span>}
        </div>
      </form>
    </Card>
  )
}
