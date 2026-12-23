import type { NasDatasetSpec, NasFolder, NasNfsSpec, NasSmbSpec } from './types'

/** The entries of an empty editor. */
export const BLANK: { dataset: NasDatasetSpec; nfs: NasNfsSpec; smb: NasSmbSpec } = {
  dataset: { name: '', kind: 'filesystem', comment: '', compression: 'inherit', quota_gib: null, size_gib: null, sparse: true, preset: 'generic' },
  nfs: { path: '', comment: '', machines: [], clients: [], networks: [], everyone: false, readonly: false, access: 'squash', map_user: null, map_group: null, enabled: true },
  smb: { name: '', path: '', comment: '', readonly: false, browsable: true, purpose: 'default', enabled: true },
}

const without = <T extends { path: string; comment: string }>({ path: _p, comment: _c, ...rest }: T) => rest
/** A new dataset or share of an editor as the folder a job step wants. `dataset`: create it when there is none. */
export function toFolder(kind: 'dataset' | 'nfs' | 'smb', spec: NasDatasetSpec | NasNfsSpec | NasSmbSpec, dataset = false): NasFolder {
  if (kind === 'dataset') {
    const d = spec as NasDatasetSpec
    return { path: `/mnt/${d.name}`, comment: d.comment, compression: d.compression, quota_gib: d.quota_gib, preset: d.preset }
  }
  const s = spec as NasNfsSpec | NasSmbSpec
  return { path: s.path, comment: s.comment, dataset, [kind]: without(s) }
}
/** The dataset, NFS share and SMB share a folder of a job step stands for. */
export function fromFolder(f: NasFolder): { dataset: NasDatasetSpec | null; nfs: NasNfsSpec | null; smb: NasSmbSpec | null } {
  const at = { path: f.path ?? '', comment: f.comment ?? '' }
  return {
    dataset: f.dataset === false ? null : { ...BLANK.dataset, name: at.path.replace(/^\/mnt\//, ''), comment: at.comment, quota_gib: f.quota_gib ?? null, compression: f.compression ?? 'inherit' },
    nfs: f.nfs ? { ...BLANK.nfs, ...f.nfs, ...at } : null,
    smb: f.smb ? { ...BLANK.smb, purpose: f.nfs ? 'multiprotocol' : 'default', ...f.smb, ...at } : null,
  }
}
