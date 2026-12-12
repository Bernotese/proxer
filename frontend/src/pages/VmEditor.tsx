import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { Card, CodeBlock, ErrorBox, Field, listToText, textToList } from '../components/ui'
import { go } from '../router'
import { LivePanel, useLiveStatus } from '../components/LiveStatus'
import { emptyVM, type AppVar, type CatalogApp, type Settings, type VM } from '../types'

type Tab = 'general' | 'hardware' | 'network' | 'access' | 'apps'
const TABS: [Tab, string][] = [['general', 'General'], ['hardware', 'Hardware'], ['network', 'Network'], ['access', 'Access'], ['apps', 'Apps']]

export default function VmEditor({ name }: { name?: string }) {
  const isNew = !name
  const [vm, setVm] = useState<VM | null>(isNew ? emptyVM() : null)
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [settings, setSettings] = useState<Settings | null>(null)
  const [catalog, setCatalog] = useState<CatalogApp[]>([])
  const [tab, setTab] = useState<Tab>('general')
  const [preview, setPreview] = useState<Record<string, string>>({})
  const [previewFile, setPreviewFile] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const live = useLiveStatus(name)

  useEffect(() => {
    api.settings().then(setSettings).catch((e) => setError(e.message))
    api.catalog().then(setCatalog).catch((e) => setError(e.message))
    if (name) api.vm(name).then((r) => { setVm(r.vm); setSecretsSet(r.secrets_set) }).catch((e) => setError(e.message))
  }, [name])

  // Live IaC preview, debounced.
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => {
    if (!vm) return
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => {
      api.preview({ ...vm, name: vm.name || 'new-vm' }).then(setPreview).catch(() => {})
    }, 300)
  }, [vm])

  const set = (patch: Partial<VM>) => { setSaved(false); setVm((v) => (v ? { ...v, ...patch } : v)) }
  const byCategory = useMemo(() => {
    const m: Record<string, CatalogApp[]> = {}
    catalog.forEach((a) => (m[a.category] ??= []).push(a))
    return m
  }, [catalog])

  if (!vm || !settings) return <><ErrorBox error={error} /><p className="muted">Loading…</p></>

  const toggleApp = (id: string) => {
    const has = vm.apps.some((a) => a.id === id)
    set({ apps: has ? vm.apps.filter((a) => a.id !== id) : [...vm.apps, { id, vars: {} }] })
  }
  const setAppVar = (id: string, key: string, value: unknown) =>
    set({ apps: vm.apps.map((a) => (a.id === id ? { ...a, vars: { ...a.vars, [key]: value } } : a)) })

  const save = async () => {
    setSaving(true); setError(null)
    try {
      const r = await api.saveVm(vm)
      setVm(r.vm); setSecretsSet(r.secrets_set); setSaved(true)
      if (isNew) go(`/vms/${r.vm.name}`)
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const remove = async () => {
    if (!name || !confirm(`Remove ${name} from the spec? It is destroyed on Proxmox at the next Deploy.`)) return
    try { await api.deleteVm(name); go('/') } catch (e) { setError((e as Error).message) }
  }

  const files = Object.keys(preview)
  return (
    <>
      <header className="page-head">
        <div>
          <a className="muted small" href="#/">← Machines</a>
          <h1>{isNew ? 'New machine' : vm.name}</h1>
        </div>
        <div className="row gap">
          {!isNew && <button className="danger" onClick={remove}>Remove</button>}
          <button className="primary" disabled={saving} onClick={save}>{saving ? 'Saving…' : saved ? 'Saved ✓' : 'Save & commit'}</button>
        </div>
      </header>
      <ErrorBox error={error} />
      {!isNew && <div className="stack-gap"><Card><LivePanel vm={vm} report={live} /></Card></div>}
      <div className="split">
        <Card>
          <div className="tabs">
            {TABS.map(([t, l]) => (
              <button key={t} className={tab === t ? 'tab active' : 'tab'} onClick={() => setTab(t)}>
                {l}{t === 'apps' && vm.apps.length ? ` (${vm.apps.length})` : ''}
              </button>
            ))}
          </div>

          {tab === 'general' && (
            <div className="form">
              <Field label="Name" hint={isNew ? 'Hostname and file name. Cannot be changed later.' : 'Renaming is not supported yet.'}>
                <input value={vm.name} disabled={!isNew} placeholder="web01" onChange={(e) => set({ name: e.target.value.toLowerCase() })} />
              </Field>
              <Field label="Description">
                <input value={vm.description} onChange={(e) => set({ description: e.target.value })} />
              </Field>
              <Field label="Template" hint="Cloud-init template VM to clone. Manage templates in Settings.">
                <select value={vm.template} onChange={(e) => set({ template: e.target.value })}>
                  {Object.entries(settings.templates).map(([k, t]) => <option key={k} value={k}>{t.label} (#{t.vmid})</option>)}
                </select>
              </Field>
              <div className="row gap">
                <Field label="Node" hint={`Default: ${settings.default_node}`}>
                  <input value={vm.node ?? ''} placeholder={settings.default_node} onChange={(e) => set({ node: e.target.value || null })} />
                </Field>
                <Field label="VM ID" hint="Empty = next free ID">
                  <input type="number" value={vm.vmid ?? ''} onChange={(e) => set({ vmid: e.target.value ? Number(e.target.value) : null })} />
                </Field>
              </div>
              <Field label="Tags" hint="Comma separated. Tags become Ansible groups and Proxmox tags.">
                <input value={vm.tags.join(', ')} onChange={(e) => set({ tags: textToList(e.target.value) })} />
              </Field>
              <label className="check"><input type="checkbox" checked={vm.started} onChange={(e) => set({ started: e.target.checked })} /> Running</label>
            </div>
          )}

          {tab === 'hardware' && (
            <div className="form">
              <Slider label="CPU cores" value={vm.cores} min={1} max={32} unit="vCPU" onChange={(cores) => set({ cores })} />
              <Slider label="Memory" value={vm.memory_mb} min={512} max={65536} step={512} unit="MB" onChange={(memory_mb) => set({ memory_mb })} />
              <Slider label="Disk" value={vm.disk.size_gb} min={8} max={1024} step={8} unit="GB" onChange={(size_gb) => set({ disk: { ...vm.disk, size_gb } })} />
              <Field label="Storage" hint={`Default: ${settings.default_storage}`}>
                <input value={vm.disk.storage ?? ''} placeholder={settings.default_storage} onChange={(e) => set({ disk: { ...vm.disk, storage: e.target.value || null } })} />
              </Field>
            </div>
          )}

          {tab === 'network' && (
            <div className="form">
              <div className="row gap">
                <Field label="Bridge" hint={`Default: ${settings.default_bridge}`}>
                  <input value={vm.network.bridge ?? ''} placeholder={settings.default_bridge} onChange={(e) => set({ network: { ...vm.network, bridge: e.target.value || null } })} />
                </Field>
                <Field label="VLAN tag">
                  <input type="number" value={vm.network.vlan ?? ''} onChange={(e) => set({ network: { ...vm.network, vlan: e.target.value ? Number(e.target.value) : null } })} />
                </Field>
              </div>
              <div className="segmented">
                {(['dhcp', 'static'] as const).map((m) => (
                  <button key={m} className={vm.network.mode === m ? 'active' : ''} onClick={() => set({ network: { ...vm.network, mode: m } })}>{m === 'dhcp' ? 'DHCP' : 'Static IP'}</button>
                ))}
              </div>
              {vm.network.mode === 'static' && (
                <div className="row gap">
                  <Field label="Address (CIDR)"><input value={vm.network.address ?? ''} placeholder="192.168.1.50/24" onChange={(e) => set({ network: { ...vm.network, address: e.target.value } })} /></Field>
                  <Field label="Gateway"><input value={vm.network.gateway ?? ''} placeholder="192.168.1.1" onChange={(e) => set({ network: { ...vm.network, gateway: e.target.value } })} /></Field>
                </div>
              )}
              {vm.network.mode === 'dhcp' && <p className="muted small">With DHCP the address is read from the QEMU guest agent after deploy, so the template needs the agent installed.</p>}
            </div>
          )}

          {tab === 'access' && (
            <div className="form">
              <Field label="User" hint="Created by cloud-init; Ansible connects as this user.">
                <input value={vm.user} onChange={(e) => set({ user: e.target.value })} />
              </Field>
              <Field label="SSH public keys" hint={settings.default_ssh_keys.length ? 'Empty = keys from Settings' : 'One per line. Add Proxer’s own key so Ansible can connect.'}>
                <textarea rows={4} value={vm.ssh_keys.join('\n')} onChange={(e) => set({ ssh_keys: e.target.value.split('\n').map((s) => s.trim()).filter(Boolean) })} />
              </Field>
            </div>
          )}

          {tab === 'apps' && (
            <div className="apps">
              {Object.entries(byCategory).map(([cat, apps]) => (
                <div key={cat}>
                  <h4 className="muted">{cat}</h4>
                  {apps.map((app) => {
                    const sel = vm.apps.find((a) => a.id === app.id)
                    return (
                      <div key={app.id} className={sel ? 'app selected' : 'app'}>
                        <label className="app-head">
                          <input type="checkbox" checked={!!sel} onChange={() => toggleApp(app.id)} />
                          <div><strong>{app.name}</strong><div className="muted small">{app.description}</div></div>
                        </label>
                        {sel && app.vars.length > 0 && (
                          <div className="app-vars">
                            {app.vars.map((v) => (
                              <AppVarInput key={v.key} v={v} value={sel.vars[v.key]}
                                isSet={secretsSet.includes(`${app.id.replace(/-/g, '_')}_${v.key}`)}
                                onChange={(val) => setAppVar(app.id, v.key, val)} />
                            ))}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title="Generated code" actions={<span className="muted small">live preview, written on save</span>}>
          <div className="tabs">
            {files.map((f, i) => <button key={f} className={previewFile === i ? 'tab active' : 'tab'} onClick={() => setPreviewFile(i)}>{f.split('/').pop()}</button>)}
          </div>
          <CodeBlock code={preview[files[previewFile]] ?? ''} />
        </Card>
      </div>
    </>
  )
}

function Slider({ label, value, min, max, step = 1, unit, onChange }: { label: string; value: number; min: number; max: number; step?: number; unit: string; onChange: (n: number) => void }) {
  return (
    <Field label={label}>
      <div className="row gap center">
        <input type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} />
        <input className="num" type="number" min={min} value={value} onChange={(e) => onChange(Number(e.target.value))} />
        <span className="muted small">{unit}</span>
      </div>
    </Field>
  )
}

function AppVarInput({ v, value, isSet, onChange }: { v: AppVar; value: unknown; isSet: boolean; onChange: (v: unknown) => void }) {
  const current = value ?? v.default
  switch (v.type) {
    case 'bool':
      return <label className="check"><input type="checkbox" checked={!!current} onChange={(e) => onChange(e.target.checked)} /> {v.label}</label>
    case 'list':
      return <Field label={v.label} hint="One per line"><textarea rows={3} value={listToText(current)} onChange={(e) => onChange(textToList(e.target.value))} /></Field>
    case 'int':
      return <Field label={v.label}><input type="number" value={Number(current ?? 0)} onChange={(e) => onChange(Number(e.target.value))} /></Field>
    case 'secret':
      return <Field label={v.label} hint={isSet ? 'Stored outside git. Leave empty to keep it.' : 'Stored outside git, never committed.'}>
        <input type="password" value={String(value ?? '')} placeholder={isSet ? '••••••••' : ''} onChange={(e) => onChange(e.target.value)} />
      </Field>
    default:
      return <Field label={v.label}><input value={String(current ?? '')} onChange={(e) => onChange(e.target.value)} /></Field>
  }
}
