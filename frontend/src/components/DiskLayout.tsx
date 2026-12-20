import { COMMON_MOUNTS, describeDisk, diskSlot, emptyDisk, emptyPartition, freeGb, layoutErrors, MAX_DATA_DISKS, MAX_PARTITIONS, partitionError } from '../diskLayout'
import type { DataDisk, Partition } from '../types'
import { Field } from './ui'

/**
 * The data disks of a machine (or of the default layout) with their partitions. `existing` = how many
 * of them the saved machine has already: those only grow, and their partitions are never made again.
 */
export function DataDisksEditor({ disks, onChange, defaultStorage, existing = 0, sizes = [] }: {
  disks: DataDisk[]; onChange: (d: DataDisk[]) => void; defaultStorage: string; existing?: number
  /** the saved size of each existing disk, to say when a smaller one will be refused */
  sizes?: number[]
}) {
  const put = (i: number, patch: Partial<DataDisk>) => onChange(disks.map((d, j) => (j === i ? { ...d, ...patch } : d)))
  const putPart = (i: number, k: number, patch: Partial<Partition>) =>
    put(i, { partitions: disks[i].partitions.map((p, j) => (j === k ? { ...p, ...patch } : p)) })
  const errors = layoutErrors(disks)
  return (
    <div className="form nic-list">
      <datalist id="common-mounts">{COMMON_MOUNTS.map((m) => <option key={m} value={m} />)}</datalist>
      {disks.length === 0 && <p className="muted small">No data disks: everything is on the boot disk.</p>}
      {disks.map((d, i) => {
        const last = d.partitions.length - 1
        const free = freeGb(d)
        return (
          <div key={i} className="nic-card">
            <div className="row between center">
              <div><strong>Disk {i + 1}</strong> <span className="muted small mono">{diskSlot(i)}</span> <span className="muted small">{describeDisk(d)}</span></div>
              <button className="small danger" aria-label={`Remove disk ${i + 1}`}
                title={i < existing ? 'Takes the disk out of the layout. It stays attached on Proxmox with its data; remove it there yourself.' : 'Remove this disk'}
                onClick={() => onChange(disks.filter((_, j) => j !== i))}>Remove</button>
            </div>
            <div className="row gap">
              <Field label="Size (GB)" hint={i < existing ? (sizes[i] && d.size_gb < sizes[i] ? `Was ${sizes[i]} GB: a disk only grows, a smaller size is refused.` : 'A disk only grows.') : ''}>
                <input type="number" min={1} max={65536} value={d.size_gb || ''} aria-label={`Size of disk ${i + 1} in GB`}
                  onChange={(e) => put(i, { size_gb: Number(e.target.value) })} />
              </Field>
              <Field label="Storage" hint={i < existing ? 'Used when the disk is created; an existing disk is not moved.' : `Default: ${defaultStorage}`}>
                <input list="pve-storages" value={d.storage ?? ''} placeholder={defaultStorage} onChange={(e) => put(i, { storage: e.target.value.trim() || null })} />
              </Field>
            </div>
            {d.partitions.length > 0 && (
              <div className="part-table" role="table" aria-label={`Partitions of disk ${i + 1}`}>
                <div className="part-row part-head" role="row">
                  <span>Mount point</span><span>File system</span><span>Size (GB)</span><span>Mount options</span><span>Label</span><span />
                </div>
                {d.partitions.map((p, k) => {
                  const err = partitionError(p)
                  return (
                    <div key={k} className="part-row" role="row">
                      <input className="mono" list="common-mounts" aria-label={`Mount point of partition ${k + 1}`} aria-invalid={!!err}
                        value={p.fs === 'swap' ? '' : p.mount ?? ''} disabled={p.fs === 'swap'} placeholder={p.fs === 'swap' ? 'swap' : '/var/lib/docker'}
                        onChange={(e) => putPart(i, k, { mount: e.target.value.trim() })} />
                      <select aria-label={`File system of partition ${k + 1}`} value={p.fs}
                        onChange={(e) => {
                          const fs = e.target.value as Partition['fs']
                          putPart(i, k, fs === 'swap' ? { fs, mount: null, options: 'sw' } : { fs, options: p.fs === 'swap' ? 'defaults' : p.options })
                        }}>
                        <option value="ext4">ext4</option><option value="xfs">xfs</option><option value="swap">swap</option>
                      </select>
                      <input type="number" min={1} aria-label={`Size of partition ${k + 1} in GB`} value={p.size_gb ?? ''}
                        placeholder={k === last ? `rest (${Math.max(free, 0)})` : ''}
                        onChange={(e) => putPart(i, k, { size_gb: e.target.value ? Number(e.target.value) : null })} />
                      <input className="mono" aria-label={`Mount options of partition ${k + 1}`} value={p.options ?? ''} placeholder="defaults"
                        onChange={(e) => putPart(i, k, { options: e.target.value.trim() })} />
                      <input className="mono" aria-label={`Label of partition ${k + 1}`} value={p.label ?? ''} maxLength={12} placeholder="none"
                        onChange={(e) => putPart(i, k, { label: e.target.value.trim() || null })} />
                      <button className="small danger" aria-label={`Remove partition ${k + 1} of disk ${i + 1}`}
                        title="Takes the partition out of the layout. One that exists on the guest stays there with its data."
                        onClick={() => put(i, { partitions: d.partitions.filter((_, j) => j !== k) })}>✕</button>
                    </div>
                  )
                })}
              </div>
            )}
            <div className="row gap center">
              <button className="small" disabled={d.partitions.length >= MAX_PARTITIONS}
                onClick={() => {
                  // the partition before takes what it would have got as "the rest", so the new one can be last
                  const parts = d.partitions.map((p, k) => (k === last && p.size_gb == null ? { ...p, size_gb: Math.max(1, Math.floor(free / 2)) } : p))
                  put(i, { partitions: [...parts, emptyPartition()] })
                }}>Add partition</button>
              <span className="muted small">
                {d.partitions.length === 0 ? 'Without partitions the disk is attached and left as it is: set it up yourself or with your own module.'
                  : last >= 0 && d.partitions[last].size_gb == null ? 'The last partition takes the rest and grows with the disk.'
                    : free > 0 ? `${free} GB of the disk are not used.` : 'The last partition grows with the disk.'}
              </span>
            </div>
          </div>
        )
      })}
      {errors.length > 0 && <ul className="bad-text small plain-list" role="alert">{errors.map((e) => <li key={e}>{e}</li>)}</ul>}
      <div><button className="small" disabled={disks.length >= MAX_DATA_DISKS} onClick={() => onChange([...disks, { ...emptyDisk(), partitions: disks.some((x) => x.partitions.some((p) => p.mount === '/data')) ? [] : emptyDisk().partitions }])}>Add data disk</button></div>
    </div>
  )
}
