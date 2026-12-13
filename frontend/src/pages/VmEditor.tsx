import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { Card, CodeBlock, ErrorBox, Field, textToList } from '../components/ui'
import { InputField } from '../components/ModuleInputs'
import { ModIcon } from './Modules'
import { go } from '../router'
import { LivePanel, useLiveStatus } from '../components/LiveStatus'
import { emptyVM, type Baseline, type ImageOut, type Module, type NodesInfo, type Settings, type VM } from '../types'

type Tab = 'general' | 'hardware' | 'network' | 'access' | 'modules'
const TABS: [Tab, string][] = [['general', 'General'], ['hardware', 'Hardware'], ['network', 'Network'], ['access', 'Access'], ['modules', 'Modules']]

export default function VmEditor({ name }: { name?: string }) {
  const isNew = !name
  const [vm, setVm] = useState<VM | null>(isNew ? emptyVM() : null)
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [settings, setSettings] = useState<Settings | null>(null)
  const [catalog, setCatalog] = useState<Module[]>([])
  const [images, setImages] = useState<ImageOut[]>([])
  const [nodes, setNodes] = useState<NodesInfo | null>(null)
  const [baseline, setBaseline] = useState<Baseline | null>(null)
  const [tab, setTab] = useState<Tab>('general')
  const [preview, setPreview] = useState<Record<string, string>>({})
  const [previewFile, setPreviewFile] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const live = useLiveStatus(name)

  useEffect(() => {
    api.settings().then(setSettings).catch((e) => setError(e.message))
    api.modules().then(setCatalog).catch((e) => setError(e.message))
    api.images().then((r) => setImages(r.images)).catch(() => {})
    api.nodes().then(setNodes).catch(() => {})
    api.baseline().then((r) => setBaseline(r.baseline)).catch(() => {})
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
    const m: Record<string, Module[]> = {}
    catalog.forEach((a) => (m[a.category] ??= []).push(a))
    return m
  }, [catalog])

  if (!vm || !settings) return <><ErrorBox error={error} /><p className="muted">Loading…</p></>

  const toggleModule = (id: string) => {
    const has = vm.modules.some((a) => a.id === id)
    set({ modules: has ? vm.modules.filter((a) => a.id !== id) : [...vm.modules, { id, inputs: {} }] })
  }
  const setInput = (id: string, key: string, value: unknown) =>
    set({ modules: vm.modules.map((a) => (a.id === id ? { ...a, inputs: { ...a.inputs, [key]: value } } : a)) })
  const storages = (nodes?.storages ?? []).filter((x) => String(x.content ?? '').includes('images')).map((x) => x.storage)
  const bridges = nodes?.bridges ?? []

  const save = async () => {
    setSaving(true); setError(null)
    try {
      const r = await api.saveVm(vm)
      setVm(r.vm); setSecretsSet(r.secrets_set); setSaved(true)
      if (isNew) go(`/vms/${r.vm.name}`)
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }
  const remove = async () => {
    if (!name || !confirm(`Remove ${name} from the spec? The VM stays on Proxmox until an apply with "allow destroy".`)) return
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
                {l}{t === 'modules' && vm.modules.length ? ` (${vm.modules.length})` : ''}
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
              <Field label="Image" hint="New machines are cloned from the newest template of this image. Build images under Images.">
                <select value={vm.image} onChange={(e) => set({ image: e.target.value })}>
                  {images.map((i) => (
                    <option key={i.id} value={i.id}>{i.name}{i.versions.length ? ` (template #${i.versions[0].vmid})` : ' (not built yet)'}</option>
                  ))}
                  {Object.entries(settings.templates).map(([k, t]) => <option key={`t:${k}`} value={k}>{t.label} (static #{t.vmid})</option>)}
                  {!images.some((i) => i.id === vm.image) && !(vm.image in settings.templates) && <option value={vm.image}>{vm.image} (unknown)</option>}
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
              <Field label="Tags" hint="Comma separated. Shown as tags in Proxmox; 'proxer' is always added.">
                <input value={vm.tags.join(', ')} onChange={(e) => set({ tags: textToList(e.target.value) })} />
              </Field>
              <label className="check"><input type="checkbox" checked={vm.started} onChange={(e) => set({ started: e.target.checked })} /> Running</label>
              <label className="check"><input type="checkbox" checked={vm.on_boot} onChange={(e) => set({ on_boot: e.target.checked })} /> Start when the Proxmox host boots</label>
              <label className="check"><input type="checkbox" checked={vm.guest_drift} onChange={(e) => set({ guest_drift: e.target.checked })} /> Check the modules on the guest during drift checks</label>
            </div>
          )}

          {tab === 'hardware' && (
            <div className="form">
              <Slider label="CPU cores" value={vm.cores} min={1} max={32} unit="vCPU" onChange={(cores) => set({ cores })} />
              <Slider label="Memory" value={vm.memory_mb} min={512} max={65536} step={512} unit="MB" onChange={(memory_mb) => set({ memory_mb })} />
              <Slider label="Disk" value={vm.disk.size_gb} min={8} max={1024} step={8} unit="GB" onChange={(size_gb) => set({ disk: { ...vm.disk, size_gb } })} />
              <Field label="Storage" hint={`Default: ${settings.default_storage}`}>
                <input list="pve-storages" value={vm.disk.storage ?? ''} placeholder={settings.default_storage} onChange={(e) => set({ disk: { ...vm.disk, storage: e.target.value || null } })} />
              </Field>
            </div>
          )}

          {tab === 'network' && (
            <div className="form">
              <div className="row gap">
                <Field label="Bridge" hint={`Default: ${settings.default_bridge}`}>
                  <input list="pve-bridges" value={vm.network.bridge ?? ''} placeholder={settings.default_bridge} onChange={(e) => set({ network: { ...vm.network, bridge: e.target.value || null } })} />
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
              <Field label="User" hint="Created by cloud-init; Proxer connects as this user over SSH.">
                <input value={vm.user} onChange={(e) => set({ user: e.target.value })} />
              </Field>
              <Field label="SSH public keys" hint={settings.default_ssh_keys.length ? 'Empty = keys from Settings' : 'One per line. Proxer’s own key is always added.'}>
                <textarea rows={4} value={vm.ssh_keys.join('\n')} onChange={(e) => set({ ssh_keys: e.target.value.split('\n').map((s) => s.trim()).filter(Boolean) })} />
              </Field>
            </div>
          )}

          {tab === 'modules' && (
            <div className="apps">
              {baseline && baseline.enabled && baseline.modules.length > 0 && (
                <div className={vm.baseline !== false && !baseline.exclude.includes(vm.name) ? 'baseline-note' : 'baseline-note off'}>
                  <div className="row between center">
                    <strong>Baseline</strong>
                    <label className="check small"><input type="checkbox" checked={vm.baseline !== false} onChange={(e) => set({ baseline: e.target.checked })} /> This machine gets the baseline</label>
                  </div>
                  <div className="chips">
                    {baseline.modules.map((b) => {
                      const m = catalog.find((x) => x.id === b.id)
                      const own = vm.modules.some((x) => x.id === b.id)
                      return <a key={b.id} className="chip" href={`#/modules/${b.id}`} title={own ? 'Also selected below: the values below win' : ''}>{m ? m.name : b.id}{own ? ' (own values)' : ''}</a>
                    })}
                  </div>
                  <div className="muted small">{baseline.exclude.includes(vm.name) ? 'Excluded in the baseline settings.' : 'Runs before the modules below. Edit it under Modules → Baseline.'}</div>
                </div>
              )}
              {Object.entries(byCategory).map(([cat, mods]) => (
                <div key={cat}>
                  <h4 className="muted">{cat}</h4>
                  {mods.map((mod) => {
                    const sel = vm.modules.find((a) => a.id === mod.id)
                    const inputs = Object.entries(mod.inputs)
                    const missing = mod.requires.filter((r) => !vm.modules.some((m) => m.id === r) && !(baseline?.enabled && vm.baseline !== false && baseline.modules.some((b) => b.id === r)))
                    const clash = mod.conflicts.filter((r) => vm.modules.some((m) => m.id === r))
                    return (
                      <div key={mod.id} className={sel ? 'app selected' : 'app'}>
                        <label className="app-head">
                          <input type="checkbox" checked={!!sel} onChange={() => toggleModule(mod.id)} />
                          <ModIcon m={mod} size={14} />
                          <div className="grow">
                            <strong>{mod.name}</strong>{mod.source === 'workspace' && <span className="chip tag"> yours</span>}
                            {mod.in_baseline && <span className="chip"> baseline</span>}
                            <div className="muted small">{mod.description}</div>
                            {sel && missing.map((r) => (
                              <div key={r} className="bad-text small">Needs the {r} module too. <button className="link small" onClick={(e) => { e.preventDefault(); toggleModule(r) }}>Add {r}</button></div>
                            ))}
                            {sel && clash.map((r) => <div key={r} className="bad-text small">Conflicts with {r} on the same machine.</div>)}
                          </div>
                          <a className="muted small" href={`#/modules/${mod.id}`} onClick={(e) => e.stopPropagation()}>details</a>
                        </label>
                        {sel && inputs.length > 0 && (
                          <div className="app-vars">
                            {inputs.map(([key, spec]) => (
                              <InputField key={key} name={key} spec={spec} value={sel.inputs[key]}
                                isSet={secretsSet.includes(`${mod.id.replace(/-/g, '_')}_${key}`)}
                                onChange={(val) => setInput(mod.id, key, val)} />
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
          <datalist id="pve-storages">{storages.map((x) => <option key={x} value={x} />)}</datalist>
          <datalist id="pve-bridges">{bridges.map((x) => <option key={x} value={x} />)}</datalist>
        </Card>

        <Card title="Preview" actions={<span className="muted small">live: spec file, Proxmox settings, module steps</span>}>
          <div className="tabs">
            {files.map((f, i) => <button key={f} className={previewFile === i ? 'tab active' : 'tab'} onClick={() => setPreviewFile(i)}>{f.startsWith('vms/') ? f.split('/').pop() : f}</button>)}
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
