import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox, Field, textToList } from '../components/ui'
import { go } from '../router'
import type { Image, ImageOut } from '../types'

const blank = (): Image => ({ id: '', name: '', url: '', checksum_url: '', os: 'ubuntu', packages: ['qemu-guest-agent'], upgrade: true, keep: 2, schedule: '' })

export default function Images() {
  const [images, setImages] = useState<ImageOut[] | null>(null)
  const [pveError, setPveError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<Image | null>(null)
  const [isNew, setIsNew] = useState(false)

  const load = () => api.images().then((r) => { setImages(r.images); setPveError(r.error) }).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

  const build = async (id: string) => {
    try { const j = await api.startJob('image-build', id); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const save = async () => {
    if (!editing) return
    setError(null)
    try {
      await api.saveImage({ ...editing, schedule: editing.schedule || null, checksum_url: editing.checksum_url || null, checksum: editing.checksum || null })
      setEditing(null); load()
    } catch (e) { setError((e as Error).message) }
  }
  const remove = async (id: string) => {
    if (!confirm(`Remove image ${id} from the spec? Templates already built stay on Proxmox.`)) return
    try { await api.deleteImage(id); load() } catch (e) { setError((e as Error).message) }
  }
  const set = (patch: Partial<Image>) => setEditing((e) => (e ? { ...e, ...patch } : e))

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Images</h1>
          <p className="muted">OS cloud images in <code>images/</code>. A build downloads and verifies the image on Proxmox, boots it once to install the guest agent and updates, and turns it into a versioned template.</p>
        </div>
        <button className="primary" onClick={() => { setEditing(blank()); setIsNew(true) }}>+ Add image</button>
      </header>
      <ErrorBox error={error} />
      {pveError && <p className="muted status-line">Proxmox unavailable, versions not shown: {pveError}</p>}
      <div className="stack">
        {images?.map((img) => (
          <Card key={img.id} title={img.name} actions={
            <div className="row gap">
              <button className="primary" onClick={() => build(img.id)}>Build now</button>
              <button onClick={() => { setEditing({ ...img }); setIsNew(false) }}>Edit</button>
              <button className="danger" onClick={() => remove(img.id)}>Remove</button>
            </div>
          }>
            <div className="specs">
              <span><code>{img.id}</code></span><span>{img.os}</span><span>keep {img.keep}</span>
              <span>{img.schedule ? <>rebuild <code>{img.schedule}</code></> : 'no schedule'}</span>
              <span>packages: {img.packages.join(', ') || 'none'}</span>
            </div>
            <p className="muted small break">{img.url}</p>
            {img.versions.length === 0
              ? <p className="muted small">Not built yet.</p>
              : (
                <table className="table">
                  <thead><tr><th>Template</th><th>VM ID</th><th>Node</th><th /></tr></thead>
                  <tbody>
                    {img.versions.map((v, i) => (
                      <tr key={v.vmid}><td><code>{v.name}</code></td><td>{v.vmid}</td><td>{v.node}</td><td>{i === 0 && <Badge tone="ok">used for new VMs</Badge>}</td></tr>
                    ))}
                  </tbody>
                </table>
              )}
          </Card>
        ))}
      </div>
      {editing && (
        <div className="modal-backdrop" onClick={() => setEditing(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <Card title={isNew ? 'Add image' : `Edit ${editing.id}`}>
              <ErrorBox error={error} />
              <div className="form">
                <div className="row gap">
                  <Field label="ID" hint="Used by VMs as image: …"><input value={editing.id} disabled={!isNew} placeholder="ubuntu-24.04" onChange={(e) => set({ id: e.target.value.toLowerCase() })} /></Field>
                  <Field label="Name"><input value={editing.name} onChange={(e) => set({ name: e.target.value })} /></Field>
                  <Field label="OS">
                    <select value={editing.os} onChange={(e) => set({ os: e.target.value as Image['os'] })}>
                      <option value="ubuntu">Ubuntu</option><option value="debian">Debian</option><option value="other">Other</option>
                    </select>
                  </Field>
                </div>
                <Field label="Image URL" hint="A cloud image (qcow2 / .img)"><input className="mono" value={editing.url} onChange={(e) => set({ url: e.target.value })} /></Field>
                <Field label="Checksum file URL" hint="SHA256SUMS or SHA512SUMS next to the image"><input className="mono" value={editing.checksum_url ?? ''} onChange={(e) => set({ checksum_url: e.target.value })} /></Field>
                <Field label="…or fixed checksum" hint="sha256:<hex>"><input className="mono" value={editing.checksum ?? ''} onChange={(e) => set({ checksum: e.target.value })} /></Field>
                <Field label="Packages baked in" hint="Comma separated. Keep qemu-guest-agent so DHCP machines report their address.">
                  <input value={editing.packages.join(', ')} onChange={(e) => set({ packages: textToList(e.target.value) })} />
                </Field>
                <div className="row gap">
                  <Field label="Rebuild schedule (cron)" hint="e.g. 0 4 * * 0 = Sundays 04:00. Empty = manual only."><input className="mono" value={editing.schedule ?? ''} onChange={(e) => set({ schedule: e.target.value })} /></Field>
                  <Field label="Versions to keep"><input type="number" min={1} max={20} value={editing.keep} onChange={(e) => set({ keep: Number(e.target.value) })} /></Field>
                  <Field label="Build disk (GB)" hint="Room for the first upgrade. VMs grow it further."><input type="number" min={2} max={1024} value={editing.build_disk_gb ?? 6} onChange={(e) => set({ build_disk_gb: Number(e.target.value) })} /></Field>
                </div>
                <label className="check"><input type="checkbox" checked={editing.upgrade} onChange={(e) => set({ upgrade: e.target.checked })} /> Upgrade all packages during the build</label>
              </div>
              <div className="row gap" style={{ marginTop: 12, justifyContent: 'flex-end' }}>
                <button onClick={() => setEditing(null)}>Cancel</button>
                <button className="primary" disabled={!editing.id || !editing.url} onClick={save}>Save & commit</button>
              </div>
            </Card>
          </div>
        </div>
      )}
    </>
  )
}
