import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, Empty, ErrorBox, Field, Led, ListInput, Modal } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import type { Image, ImageOut, VMOut } from '../types'

const blank = (): Image => ({ id: '', name: '', url: '', checksum_url: '', os: 'ubuntu', packages: ['qemu-guest-agent'], upgrade: true, keep: 2, schedule: '' })

export default function Images() {
  const [images, setImages] = useState<ImageOut[] | null>(null)
  const [pveError, setPveError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<Image | null>(null)
  const [isNew, setIsNew] = useState(false)
  const [vms, setVms] = useState<VMOut[]>([])

  const load = () => {
    api.images().then((r) => { setImages(r.images); setPveError(r.error) }).catch((e) => setError(e.message))
    api.vms().then(setVms).catch(() => {})
  }
  useEffect(() => { load() }, [])
  const usedBy = (id: string) => vms.filter(({ vm }) => vm.image === id).map(({ vm }) => vm.name)

  const build = async (id: string) => {
    try { const j = await api.startJob('image-build', id); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const save = async () => {
    if (!editing) return
    setError(null)
    try {
      await api.saveImage({ ...editing, schedule: editing.schedule || null, checksum_url: editing.checksum_url || null, checksum: editing.checksum || null,
        node: editing.node || null, storage: editing.storage || null })
      setEditing(null); load()
    } catch (e) { setError((e as Error).message) }
  }
  const remove = async (id: string) => {
    const users = usedBy(id)
    if (users.length) { setError(`Image ${id} is used by ${users.join(', ')}. Move those machines to another image first.`); return }
    if (!confirm(`Remove image ${id} from the spec? Templates already built stay on Proxmox.`)) return
    try { await api.deleteImage(id); load() } catch (e) { setError((e as Error).message) }
  }
  const set = (patch: Partial<Image>) => setEditing((e) => (e ? { ...e, ...patch } : e))

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Images</h1>
          <p>OS cloud images in <code>images/</code>. A build downloads and verifies the image on Proxmox, boots it once to install the guest agent and updates, and turns it into a versioned template.</p>
        </div>
        <button className="primary" onClick={() => { setEditing(blank()); setIsNew(true) }}><Icon name="plus" />Add image</button>
      </header>
      <ErrorBox error={error} />
      {pveError && <p className="status-line warn-text"><Led tone="warn" />Proxmox unavailable, built versions are not shown: {pveError}</p>}
      {images && images.length === 0 && (
        <Card>
          <Empty title="No images yet" action={<button className="primary" onClick={() => { setEditing(blank()); setIsNew(true) }}><Icon name="plus" />Add an image</button>}>
            An image is an OS cloud image (Ubuntu, Debian, …) that Proxer turns into a Proxmox template. Every machine starts from one.
          </Empty>
        </Card>
      )}
      <div className="stack">
        {images?.map((img) => (
          <Card key={img.id} className="img-card" title={<><Led tone={img.versions.length ? 'ok' : 'none'} label={img.versions.length ? 'built' : pveError ? 'unknown, Proxmox unavailable' : 'not built yet'} />{img.name || img.id}</>} actions={
            <>
              <button className="primary" onClick={() => build(img.id)}><Icon name="play" />Build now</button>
              <button onClick={() => { setEditing({ ...img }); setIsNew(false) }}><Icon name="edit" />Edit</button>
              <button className="danger" onClick={() => remove(img.id)}><Icon name="trash" />Remove</button>
            </>
          }>
            <dl className="img-facts">
              <div><dt>ID</dt><dd>{img.id}</dd></div>
              <div><dt>OS</dt><dd>{img.os}</dd></div>
              <div><dt>Versions kept</dt><dd>{img.keep}</dd></div>
              <div><dt>Rebuild</dt><dd>{img.schedule || 'manual only'}</dd></div>
              <div><dt>Packages baked in</dt><dd>{img.packages.join(', ') || 'none'}</dd></div>
              {(img.node || img.storage) && <div><dt>Placement</dt><dd>{img.node ?? 'default node'} / {img.storage ?? 'default storage'}</dd></div>}
              <div><dt>Used by</dt><dd>{usedBy(img.id).join(', ') || 'no machine'}</dd></div>
            </dl>
            <div className="img-url" title="Image URL">{img.url}</div>
            {img.versions.length === 0
              ? <p className="muted small">{pveError ? 'Built versions are unknown while Proxmox is unavailable.' : 'Not built yet. Build it once before you create machines from it.'}</p>
              : (
                <ol className="versions" aria-label="Built templates, newest first">
                  {img.versions.map((v, i) => (
                    <li key={v.vmid} className={i === 0 ? 'current' : ''}>
                      <Led tone={i === 0 ? 'ok' : 'off'} />
                      <code>{v.name}</code>
                      <span className="muted mono">#{v.vmid} on {v.node}</span>
                      {i === 0 ? <Badge tone="ok">used for new machines</Badge> : <span className="muted small">older</span>}
                    </li>
                  ))}
                </ol>
              )}
          </Card>
        ))}
      </div>
      {editing && (
        <Modal title={isNew ? 'Add image' : `Edit ${editing.id}`} onClose={() => setEditing(null)}>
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
                  <ListInput value={editing.packages} onChange={(packages) => set({ packages })} />
                </Field>
                <div className="row gap">
                  <Field label="Rebuild schedule (cron)" hint="e.g. 0 4 * * 0 = Sundays 04:00. Empty = manual only."><input className="mono" value={editing.schedule ?? ''} onChange={(e) => set({ schedule: e.target.value })} /></Field>
                  <Field label="Versions to keep"><input type="number" min={1} max={20} value={editing.keep} onChange={(e) => set({ keep: Number(e.target.value) })} /></Field>
                  <Field label="Build disk (GB)" hint="Room for the first upgrade. VMs grow it further."><input type="number" min={2} max={1024} value={editing.build_disk_gb ?? 6} onChange={(e) => set({ build_disk_gb: Number(e.target.value) })} /></Field>
                </div>
                <div className="row gap">
                  <Field label="Build on node" hint="Empty = the default node from Settings"><input value={editing.node ?? ''} placeholder="default node" onChange={(e) => set({ node: e.target.value })} /></Field>
                  <Field label="Template storage" hint="Empty = the default storage from Settings"><input value={editing.storage ?? ''} placeholder="default storage" onChange={(e) => set({ storage: e.target.value })} /></Field>
                </div>
                <label className="check"><input type="checkbox" checked={editing.upgrade} onChange={(e) => set({ upgrade: e.target.checked })} /> Upgrade all packages during the build</label>
              </div>
              <div className="row gap" style={{ marginTop: 12, justifyContent: 'flex-end' }}>
                <button onClick={() => setEditing(null)}>Cancel</button>
                <button className="primary" disabled={!editing.id || !editing.url} onClick={save}>Save & commit</button>
              </div>
        </Modal>
      )}
    </>
  )
}
