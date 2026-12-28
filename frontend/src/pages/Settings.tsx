import { useEffect, useState } from 'react'
import { api } from '../api'
import { Card, ErrorBox, Field, FormArea, ListInput } from '../components/ui'
import { DataDisksEditor } from '../components/DiskLayout'
import { LOGOS } from '../components/looks'
import { GitRemoteCard } from '../components/GitRemoteCard'
import { SettingsBar, SettingsSave } from '../components/SettingsSave'
import { openSection, useSection, useSettingsDraft } from '../settingsDraft'
import type { Check, Connection, ImageOut, Info, NodesInfo, Settings } from '../types'

const SECTIONS = [
  ['ready', 'Ready to roll out?'], ['proxmox', 'Proxmox connection'], ['defaults', 'Defaults for new machines'], ['runs', 'Runs'],
  ['proxer', 'This Proxer'], ['git', 'Git remote'], ['hub', 'Hub'], ['resources', 'Proxmox resources'], ['logos', 'Logos'],
] as const

/** How Proxer itself works. The channels, the accounts and the connections have pages of their own beside it. */
export default function SettingsPage({ section }: { section?: string }) {
  const draft = useSettingsDraft()
  const { s, set, admin, error, epoch, changed } = draft
  // the test asks the server, and the server knows the saved address only
  const unsavedConn = 'proxmox_endpoint' in changed || 'proxmox_insecure' in changed
  const [info, setInfo] = useState<Info | null>(null)
  const [newKey, setNewKey] = useState('')
  const [check, setCheck] = useState<string | null>(null)
  const [conn, setConn] = useState<Connection | null>(null)
  const [images, setImages] = useState<ImageOut[] | null>(null)  // null: not loaded (yet)
  const [pve, setPve] = useState<(NodesInfo & { of: string }) | null>(null)  // what Proxmox has, for the select lists, and of which node; null: not known
  useSection(section, !!s)
  const testConnection = async () => {
    setCheck('Checking…')
    try {
      const r = await api.checkProxmox()
      setCheck(r.ok ? `Connected: Proxmox VE ${r.version}` : `Failed: ${r.error}`)
    } catch (e) { setCheck(`Failed: ${(e as Error).message}`) }
  }

  useEffect(() => {
    api.info().then(setInfo).catch(() => {})
    api.connection().then(setConn).catch(() => {})
    api.images().then((r) => setImages(r.images)).catch(() => setImages(null))
      }, [])
  // the storages and bridges Proxmox lists are those of the saved default node: read again when that was saved
  const savedNode = s && !('default_node' in changed) ? s.default_node : null
  useEffect(() => {
    if (savedNode === null) return
    api.nodes().then((r) => setPve(r.ok ? { ...r, of: savedNode } : null)).catch(() => setPve(null))
  }, [savedNode])
  if (!s) return <ErrorBox error={error} />

  const otherNode = !!pve && pve.of !== s.default_node  // the lists describe another node than the one chosen
  const setTpl = (key: string, patch: Partial<Settings['templates'][string]>) =>
    set({ templates: { ...s.templates, [key]: { ...s.templates[key], ...patch } } })

  return (
    <>
      <header className="page-head">
        <div><h1>Settings</h1><p>Stored in <code>proxer.yaml</code> in the workspace. Saving makes a commit.</p></div>
        <SettingsSave draft={draft} />
      </header>
      <ErrorBox error={error} />
      <div className="settings-grid">
      <nav className="settings-toc" aria-label="Settings sections">
        {SECTIONS.map(([id, label]) => (
          <a key={id} href={`#/settings/${id}`} onClick={(e) => { e.preventDefault(); openSection(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }}>{label}</a>
        ))}
      </nav>
      <div className="stack">
        <ReadinessCard />
        <Card id="s-proxmox" title="Proxmox connection" actions={<button onClick={testConnection} disabled={unsavedConn} title={unsavedConn ? 'Save first: the test uses the saved address' : 'Uses the saved settings'}>Test connection</button>}>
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
            {unsavedConn && <p className="muted small">Save the settings to test this address: the test uses what is saved.</p>}
            {check && !unsavedConn && <p className={check.startsWith('Connected') ? 'ok-text small' : check.startsWith('Failed') ? 'bad-text small' : 'muted small'}>{check}</p>}
          </div></FormArea>
        </Card>
        <Card id="s-defaults" title="Defaults for new machines">
          <FormArea readOnly={!admin}><div className="form">
            <div className="row gap">
              <Field label="Node"><Known value={s.default_node} known={nodeNames(pve)} onChange={(default_node) => set({ default_node })} /></Field>
              <Field label="Storage"><Known value={s.default_storage} known={otherNode ? null : diskStorages(pve)} onChange={(default_storage) => set({ default_storage })} /></Field>
              <Field label="Bridge"><Known value={s.default_bridge} known={otherNode ? null : pve?.bridges ?? null} onChange={(default_bridge) => set({ default_bridge })} /></Field>
            </div>
            {otherNode && <p className="muted small">Storage and bridge are typed by hand for now: the lists are those of {pve?.of}. After the save they are those of {s.default_node}.</p>}
            {!pve && <p className="muted small">Proxmox did not answer, so these are typed by hand; with a connection they are lists of what Proxmox has.</p>}
            <Field label="Default image" hint="A new machine starts with this image; a spec file or API request without an image uses it. Existing machines keep theirs.">
              <select value={s.default_image} onChange={(e) => set({ default_image: e.target.value })}>
                <option value="">none (each machine picks its own)</option>
                {(images ?? []).filter((i) => !i.appliance || i.id === s.default_image).map((i) => <option key={i.id} value={i.id}>{i.name}{i.appliance ? ' (appliance)' : i.versions.length ? '' : ' (not built yet)'}</option>)}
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
            {info?.ssh_public_key && (
              <p className="muted small">Proxer's SSH key: <code className="break">{info.ssh_public_key}</code></p>
            )}
          </div></FormArea>
        </Card>
        <Card id="s-runs" title="Runs">
          <FormArea readOnly={!admin}><div className="form">
            <div className="row gap">
              <Field label="Machines checked at once" hint="For runs that only read: checks, drift, updates, space. 1 = one after the other"><input type="number" min={1} max={16} value={s.parallel_machines} onChange={(e) => set({ parallel_machines: Number(e.target.value) })} /></Field>
              <Field label="Runs at the same time" hint="Only runs that cannot get in each other's way. 1 = one at a time"><input type="number" min={1} max={8} value={s.parallel_runs} onChange={(e) => set({ parallel_runs: Number(e.target.value) })} /></Field>
            </div>
            <p className="muted small">How often Proxer checks for drift and asks the services is set under <a href="#/checks">Checks</a>.</p>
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
          </div></FormArea>
        </Card>
        <Card id="s-proxer" title="This Proxer" actions={<a className="muted small" href="#/service">Port, certificate and restart: Proxer service</a>}>
          <FormArea readOnly={!admin}><div className="form">
            <Field label="Public URL" hint="How people reach Proxer, e.g. https://proxer.lab:8443. Used for links in notifications."><input value={s.public_url ?? ''} placeholder="https://proxer.lab:8443" onChange={(e) => set({ public_url: e.target.value || null })} /></Field>
            <Field label="ACME account e-mail (optional)" hint="Contact for Let's Encrypt accounts of certificates that name none. Let's Encrypt no longer sends expiry mails.">
              <input type="email" value={s.acme_email ?? ''} placeholder="none" onChange={(e) => set({ acme_email: e.target.value.trim() || null })} />
            </Field>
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
        <GitRemoteCard remote={s.git_remote} admin={admin} savedEpoch={epoch} onChange={(git_remote) => set({ git_remote })} />
        <Card id="s-hub" title="Hub" actions={<a className="muted small" href="#/modules/~hub">Open the hub</a>}>
          <FormArea readOnly={!admin}><div className="form">
            <Field label="Indexes" hint="Where modules, images and sets are installed from: one address of an index.json per line, searched in this order. Empty = no hub.">
              <ListInput rows={2} className="mono" value={s.hub?.sources ?? []} placeholder="https://…/index.json"
                onChange={(sources) => set({ hub: { refresh_hours: s.hub?.refresh_hours ?? 24, sources } })} />
            </Field>
            <Field label="Fetched again every (hours)" hint="0 = only when somebody presses “Refresh” on the hub page">
              <input type="number" className="num" min={0} max={720} value={s.hub?.refresh_hours ?? 24}
                onChange={(e) => set({ hub: { sources: s.hub?.sources ?? [], refresh_hours: Number(e.target.value) } })} />
            </Field>
          </div></FormArea>
        </Card>
        <section id="s-resources" className="card"><details className="card-fold"><summary><h2>Proxmox resources</h2><span className="muted small">set by the installer; rarely changed</span></summary>
          <FormArea readOnly={!admin}><div className="form">
            <div className="row gap">
              <Field label="Proxer storage" hint="Directory storage on the host with content snippets + import"><input value={s.proxer_storage} onChange={(e) => set({ proxer_storage: e.target.value })} /></Field>
              <Field label="Mounted in the container at" hint="Set by the installer"><input value={s.storage_mount} readOnly /></Field>
              <Field label="Proxmox pool" hint="New VMs and templates go here; Proxer's role is granted on it"><input value={s.proxmox_pool ?? ''} placeholder="none" onChange={(e) => set({ proxmox_pool: e.target.value || null })} /></Field>
            </div>
            <div className="row gap">
              <Field label="Template VM IDs from"><input type="number" value={s.template_vmid_min} onChange={(e) => set({ template_vmid_min: Number(e.target.value) })} /></Field>
              <Field label="to"><input type="number" value={s.template_vmid_max} onChange={(e) => set({ template_vmid_max: Number(e.target.value) })} /></Field>
            </div>
            <div className="field" id="s-templates">
              <span className="field-label">Static templates</span>
              <span className="field-hint">Existing cloud-init templates on Proxmox that machines can be cloned from. Usually you build images instead.</span>
          <div className="table-wrap"><table className="table">
            <thead><tr><th>Key</th><th>Label</th><th>VM ID</th><th>Node</th><th><span className="sr-only">Actions</span></th></tr></thead>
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
            </div>
          </div></FormArea>
        </details></section>
        <LogosCard />
      </div>
      </div>
      <SettingsBar draft={draft} />
    </>
  )
}

const nodeNames = (pve: NodesInfo | null) => (pve?.nodes ? pve.nodes.map((n) => String(n.node)).sort() : null)
/** Storages that take the disks of VMs or containers. */
const diskStorages = (pve: NodesInfo | null) =>
  (pve?.storages ? [...new Set(pve.storages.filter((x) => /images|rootdir/.test(x.content ?? '')).map((x) => x.storage))].sort() : null)

/**
 * A name of something on Proxmox: a list of what is there, or a text field while Proxmox does not say. A saved
 * value that Proxmox does not have stays in the list, marked, so opening the page changes nothing.
 */
function Known({ value, known, onChange }: { value: string; known: string[] | null; onChange: (v: string) => void }) {
  if (!known?.length) return <input value={value} onChange={(e) => onChange(e.target.value)} />
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      {!known.includes(value) && <option value={value}>{value ? `${value} (not on Proxmox)` : 'none'}</option>}
      {known.map((k) => <option key={k} value={k}>{k}</option>)}
    </select>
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
  const warned = checks?.filter((c) => !c.ok && c.warn_only).length ?? 0
  const fine = checks?.filter((c) => c.ok) ?? []
  return (
    <Card id="s-ready" title="Ready to roll out?" actions={<button onClick={load} disabled={busy}>{busy ? 'Checking…' : 'Check again'}</button>}>
      <ErrorBox error={error} />
      {checks && (
        <>
          <p className={failed ? 'bad-text small' : 'ok-text small'}>
            {failed ? `${failed} check${failed > 1 ? 's' : ''} failed. Fix these before the first rollout.` : `Everything needed for a rollout is in place.${warned ? ` ${warned} ${warned === 1 ? 'warning' : 'warnings'} to look at, none stops a rollout.` : ''}`}
          </p>
          <ul className="checks">
            {checks.filter((c) => !c.ok).map((c) => <CheckLine key={c.id} c={c} />)}
          </ul>
          {fine.length > 0 && <details><summary className="muted small">{fine.length} {fine.length === 1 ? 'check' : 'checks'} passed</summary><ul className="checks">{fine.map((c) => <CheckLine key={c.id} c={c} />)}</ul></details>}
        </>
      )}
    </Card>
  )
}

function CheckLine({ c }: { c: Check }) {
  return (
    <li className={c.ok ? 'ok' : c.warn_only ? 'warn-item' : 'bad'}>
      <span className="mark" aria-label={c.ok ? 'ok' : c.warn_only ? 'warning' : 'failed'}>{c.ok ? '✔' : c.warn_only ? '!' : '✘'}</span>
      <div>
        <div>{c.label}{c.detail && <span className="muted">: {c.detail}</span>}</div>
        {!c.ok && c.hint && <div className="muted small">{c.hint}</div>}
      </div>
    </li>
  )
}

/** Whose logos the pages show: their owners ask to be named. */
function LogosCard() {
  return (
    <section id="s-logos" className="card"><details className="card-fold"><summary><h2>Logos</h2><span className="muted small">whose they are</span></summary>
      <p className="muted small">The logos of other projects only show which software is meant. Their owners have no part in Proxer and do not endorse it.</p>
      <ul className="logo-list">
        {Object.values(LOGOS).map((l) => (
          <li key={l.name}><span className="mod-icon logo" style={{ width: 32, height: 32 }}><img src={l.src} alt="" /></span>
            <div><a href={l.home} target="_blank" rel="noreferrer">{l.name}</a><div className="muted small">{l.credit} {l.licence}.</div></div></li>
        ))}
      </ul>
    </details></section>
  )
}
