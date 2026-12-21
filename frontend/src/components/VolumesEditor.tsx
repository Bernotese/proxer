import { COMMON_MOUNTS, MAX_VOLUMES, volumeErrors } from '../diskLayout'
import type { Volume } from '../types'
import { Field } from './ui'

/**
 * The volumes of a container next to its root disk. A volume is known by its mount point. `saved` = the size per
 * mount point the saved container has already: those only grow and are not moved.
 */
export function VolumesEditor({ volumes, onChange, defaultStorage, saved = {} }: {
  volumes: Volume[]; onChange: (v: Volume[]) => void; defaultStorage: string; saved?: Record<string, number>
}) {
  const put = (i: number, patch: Partial<Volume>) => onChange(volumes.map((v, j) => (j === i ? { ...v, ...patch } : v)))
  const errors = volumeErrors(volumes)
  return (
    <div className="form nic-list">
      <datalist id="volume-mounts">{COMMON_MOUNTS.map((m) => <option key={m} value={m} />)}</datalist>
      {volumes.length === 0 && <p className="muted small">No volumes: everything is on the root disk.</p>}
      {volumes.map((v, i) => {
        const was = saved[v.mount]
        return (
          <div key={i} className="nic-card">
            <div className="row between center">
              <strong>Volume {i + 1}</strong>
              <button className="small danger" aria-label={`Remove volume ${i + 1}`}
                title={was ? 'Takes the volume out of the spec. It stays on the container with its data; remove it on Proxmox yourself.' : 'Remove this volume'}
                onClick={() => onChange(volumes.filter((_, j) => j !== i))}>Remove</button>
            </div>
            <div className="row gap">
              <Field label="Mount point">
                <input className="mono" list="volume-mounts" value={v.mount} placeholder="/srv/data" aria-label={`Mount point of volume ${i + 1}`}
                  onChange={(e) => put(i, { mount: e.target.value.trim() })} />
              </Field>
              <Field label="Size (GB)" hint={was ? (v.size_gb < was ? `Was ${was} GB: a volume only grows, a smaller size is refused.` : 'A volume only grows.') : ''}>
                <input type="number" min={1} max={65536} value={v.size_gb || ''} aria-label={`Size of volume ${i + 1} in GB`}
                  onChange={(e) => put(i, { size_gb: Number(e.target.value) })} />
              </Field>
              <Field label="Storage" hint={was ? 'Used when the volume is created; an existing one is not moved.' : `Default: ${defaultStorage}`}>
                <input list="pve-storages" value={v.storage ?? ''} placeholder={defaultStorage} aria-label={`Storage of volume ${i + 1}`}
                  onChange={(e) => put(i, { storage: e.target.value.trim() || null })} />
              </Field>
            </div>
            <label className="check"><input type="checkbox" checked={v.backup} onChange={(e) => put(i, { backup: e.target.checked })} /> Part of the container’s backups</label>
          </div>
        )
      })}
      {errors.length > 0 && <ul className="bad-text small plain-list" role="alert">{errors.map((e) => <li key={e}>{e}</li>)}</ul>}
      <div><button className="small" disabled={volumes.length >= MAX_VOLUMES} onClick={() => onChange([...volumes, { mount: '', size_gb: 8, storage: null, backup: true }])}>Add volume</button></div>
    </div>
  )
}
