import { useEffect, useState } from 'react'
import { api } from '../api'
import { Card, ErrorBox, Field } from '../components/ui'
import type { Info, Settings } from '../types'

export default function SettingsPage() {
  const [s, setS] = useState<Settings | null>(null)
  const [info, setInfo] = useState<Info | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [newKey, setNewKey] = useState('')
  const [check, setCheck] = useState<string | null>(null)
  const testConnection = async () => {
    setCheck('Checking…')
    try {
      const r = await api.checkProxmox()
      setCheck(r.ok ? `Connected: Proxmox VE ${r.version}` : `Failed: ${r.error}`)
    } catch (e) { setCheck(`Failed: ${(e as Error).message}`) }
  }

  useEffect(() => {
    api.settings().then(setS).catch((e) => setError(e.message))
    api.info().then(setInfo).catch(() => {})
  }, [])
  if (!s) return <ErrorBox error={error} />

  const set = (patch: Partial<Settings>) => { setSaved(false); setS({ ...s, ...patch }) }
  const save = async () => {
    setError(null)
    try { setS(await api.saveSettings(s)); setSaved(true) } catch (e) { setError((e as Error).message) }
  }
  const setTpl = (key: string, patch: Partial<Settings['templates'][string]>) =>
    set({ templates: { ...s.templates, [key]: { ...s.templates[key], ...patch } } })

  return (
    <>
      <header className="page-head">
        <div><h1>Settings</h1><p className="muted">Stored in <code>proxer.yaml</code> in the workspace.</p></div>
        <button className="primary" onClick={save}>{saved ? 'Saved ✓' : 'Save & commit'}</button>
      </header>
      <ErrorBox error={error} />
      <div className="stack">
        <Card title="Proxmox connection" actions={<button onClick={testConnection} title="Uses the saved settings">Test connection</button>}>
          <div className="form">
            <Field label="API endpoint"><input value={s.proxmox_endpoint} onChange={(e) => set({ proxmox_endpoint: e.target.value })} /></Field>
            <label className="check"><input type="checkbox" checked={s.proxmox_insecure} onChange={(e) => set({ proxmox_insecure: e.target.checked })} /> Accept self-signed certificate</label>
            <p className="muted small">
              The API token is never stored in the repo. Put <code>PROXMOX_VE_API_TOKEN=user@pam!proxer=…</code> in{' '}
              <code>{info?.secrets_file ?? '/etc/proxer/secrets.env'}</code>{' '}
              {info && (info.secrets_present ? <span className="ok-text">(found)</span> : <span className="bad-text">(missing)</span>)}
            </p>
            {check && <p className={check.startsWith('Connected') ? 'ok-text small' : check.startsWith('Failed') ? 'bad-text small' : 'muted small'}>{check}</p>}
          </div>
        </Card>
        <Card title="Defaults">
          <div className="form">
            <div className="row gap">
              <Field label="Node"><input value={s.default_node} onChange={(e) => set({ default_node: e.target.value })} /></Field>
              <Field label="Storage"><input value={s.default_storage} onChange={(e) => set({ default_storage: e.target.value })} /></Field>
              <Field label="Bridge"><input value={s.default_bridge} onChange={(e) => set({ default_bridge: e.target.value })} /></Field>
            </div>
            <Field label="Default SSH public keys" hint="One per line. Used when a machine has no keys of its own.">
              <textarea rows={3} value={s.default_ssh_keys.join('\n')} onChange={(e) => set({ default_ssh_keys: e.target.value.split('\n').map((x) => x.trim()).filter(Boolean) })} />
            </Field>
          </div>
        </Card>
        <Card title="Templates" actions={<span className="muted small">cloud-init template VMs on Proxmox</span>}>
          <table className="table">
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
          </table>
          <div className="row gap" style={{ marginTop: 12 }}>
            <input placeholder="new-template-key" value={newKey} onChange={(e) => setNewKey(e.target.value.toLowerCase())} />
            <button disabled={!newKey || newKey in s.templates} onClick={() => { setTpl(newKey, { label: newKey, vmid: 9000 }); setNewKey('') }}>Add template</button>
          </div>
        </Card>
      </div>
    </>
  )
}
