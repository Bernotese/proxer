import { BLANK, fromFolder } from '../nasFolders'
import type { MachineRef, NasDatasetSpec, NasFolder, NasNfsSpec, NasSmbSpec } from '../types'
import { Field, ListInput } from './ui'

const PURPOSE = { default: 'General', multiprotocol: 'Together with an NFS share', timemachine: 'Time Machine backups' }

/** The options of a job step `nas-share`: the folder, its dataset, and how it is shared. */
export function FolderFields({ folder, vms, paths, onChange }: { folder: NasFolder; vms: MachineRef[]; paths: string[]; onChange: (f: NasFolder) => void }) {
  const set = (p: Partial<NasFolder>) => onChange({ ...folder, ...p })
  const { nfs, smb } = fromFolder(folder)
  const own = folder.dataset !== false
  const there = paths.includes(folder.path)
  const share = (p: Partial<NasNfsSpec & NasSmbSpec>) => {
    const { path: _p, comment: _c, ...rest } = p
    return rest
  }
  return (
    <div className="stack tight">
      <div className="row gap wrap">
        <PathField path={folder.path ?? ''} paths={paths} set={set} hint={there ? 'It is on the NAS already and stays as it is, with its data.' : '/mnt/pool/name'} />
        <Field label="Comment (optional)"><input value={folder.comment ?? ''} maxLength={200} onChange={(e) => set({ comment: e.target.value })} /></Field>
      </div>
      <label className="check"><input type="checkbox" checked={own} onChange={(e) => set(e.target.checked ? { dataset: true } : { dataset: false, quota_gib: null, compression: 'inherit', preset: null })} /> <span>Create the dataset when there is none. Untick it for a folder inside another dataset.</span></label>
      {own && (
        <div className="row gap wrap">
          <Field label="At most (GiB)" hint="Empty = no limit"><input className="num" type="number" min={1} value={folder.quota_gib ?? ''} onChange={(e) => set({ quota_gib: e.target.value ? Math.max(1, Math.round(Number(e.target.value))) : null })} /></Field>
          <Field label="Compression">
            <select value={folder.compression ?? 'inherit'} onChange={(e) => set({ compression: e.target.value as NasDatasetSpec['compression'] })}>
              <option value="inherit">as the parent</option><option value="lz4">LZ4 (fast)</option><option value="zstd">ZSTD (smaller)</option><option value="off">off</option>
            </select>
          </Field>
        </div>
      )}
      <fieldset className="hub-choice plain">
        <legend><label className="check"><input type="checkbox" checked={!!nfs} onChange={(e) => set({ nfs: e.target.checked ? share(BLANK.nfs) : null })} /> NFS share (Linux machines, Proxmox)</label></legend>
        {nfs ? <NfsFields s={nfs} vms={vms} set={(p) => set({ nfs: share({ ...nfs, ...p }) })} /> : <span className="muted small">Not shared over NFS.</span>}
      </fieldset>
      <fieldset className="hub-choice plain">
        <legend><label className="check"><input type="checkbox" checked={!!smb} onChange={(e) => set({ smb: e.target.checked ? share({ ...BLANK.smb, purpose: nfs ? 'multiprotocol' : 'default' }) : null })} /> SMB share (Windows, macOS)</label></legend>
        {smb ? <SmbFields s={smb} set={(p) => set({ smb: share({ ...smb, ...p }) })} /> : <span className="muted small">Not shared over SMB.</span>}
      </fieldset>
    </div>
  )
}

export function PathField({ path, paths, set, disabled, hint }: { path: string; paths: string[]; set: (p: { path: string }) => void; disabled?: boolean; hint?: string }) {
  return (
    <Field label="Path" hint={hint ?? (disabled ? 'Fixed: another path is another share.' : 'A dataset, or a folder in it that exists.')}>
      <input className="mono" list="nas-paths" value={path} disabled={disabled} placeholder="/mnt/tank/media" onChange={(e) => set({ path: e.target.value })} />
      <datalist id="nas-paths">{paths.map((p) => <option key={p} value={p} />)}</datalist>
    </Field>
  )
}

/** `paths` left out: the path and the comment are asked for somewhere else. */
export function NfsFields({ s, isNew = true, vms, paths, set }: { s: NasNfsSpec; isNew?: boolean; vms: MachineRef[]; paths?: string[]; set: (p: Partial<NasNfsSpec>) => void }) {
  const names = [...new Set([...vms.map((v) => v.name), ...s.machines])]
  return <>
    {paths && <>
      <PathField path={s.path} paths={paths} set={set} disabled={!isNew} />
      <Field label="Comment (optional)"><input value={s.comment} maxLength={200} onChange={(e) => set({ comment: e.target.value })} /></Field>
    </>}
    <label className="check"><input type="checkbox" checked={s.everyone} onChange={(e) => set(e.target.checked ? { everyone: true, machines: [], clients: [], networks: [] } : { everyone: false })} /> Everyone who reaches the NAS may mount it</label>
    {!s.everyone && <>
      <fieldset className="nas-machines">
        <legend>Machines of Proxer <span className="muted small">(their current addresses are used)</span></legend>
        {names.length === 0 && <span className="muted small">None yet.</span>}
        {names.map((n) => {
          const vm = vms.find((v) => v.name === n)
          return <label key={n} className="check"><input type="checkbox" checked={s.machines.includes(n)} onChange={(e) => set({ machines: e.target.checked ? [...s.machines, n] : s.machines.filter((m) => m !== n) })} /> {n}{!vm ? <span className="bad-text small">not in the workspace</span> : !vm.address && <span className="muted small">no address yet</span>}</label>
        })}
      </fieldset>
      <div className="row gap wrap">
        <Field label="Networks" hint="One per line."><ListInput className="mono" value={s.networks} placeholder="192.168.1.0/24" onChange={(networks) => set({ networks })} /></Field>
        <Field label="Other clients" hint="Addresses or host names, one per line."><ListInput className="mono" value={s.clients} placeholder="192.168.1.50" onChange={(clients) => set({ clients })} /></Field>
      </div>
    </>}
    <Field label="Rights of the clients" hint={{ squash: 'Users keep their numeric ids; root of a client becomes nobody.', root: 'Root of a client is root on the share. Containers and backups often need it; only for clients you trust.', all: 'Whoever writes, the files belong to this user of the NAS.' }[s.access]}>
      <select value={s.access} onChange={(e) => set({ access: e.target.value as NasNfsSpec['access'], ...(e.target.value !== 'all' && { map_user: null, map_group: null }) })}>
        <option value="squash">Normal (root has no special rights)</option><option value="root">Root stays root</option><option value="all">Everyone acts as one user</option>
      </select>
    </Field>
    {s.access === 'all' && <div className="row gap wrap">
      <Field label="User on the NAS"><input className="mono" value={s.map_user ?? ''} onChange={(e) => set({ map_user: e.target.value.trim() || null })} /></Field>
      <Field label="Group (optional)"><input className="mono" value={s.map_group ?? ''} onChange={(e) => set({ map_group: e.target.value.trim() || null })} /></Field>
    </div>}
    <div className="row gap wrap">
      <label className="check"><input type="checkbox" checked={s.readonly} onChange={(e) => set({ readonly: e.target.checked })} /> Read only</label>
      <label className="check"><input type="checkbox" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
    </div>
  </>
}

export function SmbFields({ s, fixed = false, paths, set }: { s: NasSmbSpec; fixed?: boolean; paths?: string[]; set: (p: Partial<NasSmbSpec>) => void }) {
  return <>
    <Field label="Name" hint={`What people see on the network. Another name is another share: the old one ${paths ? 'is removed, its files stay' : 'stays on the NAS until you remove it there'}.`}><input value={s.name} placeholder="Media" onChange={(e) => set({ name: e.target.value })} /></Field>
    {paths && <>
      <PathField path={s.path} paths={paths} set={set} />
      <Field label="Comment (optional)"><input value={s.comment} maxLength={200} onChange={(e) => set({ comment: e.target.value })} /></Field>
    </>}
    <Field label="Purpose" hint={fixed ? 'Only counts when the share is created.' : undefined}>
      <select value={s.purpose} disabled={fixed} onChange={(e) => set({ purpose: e.target.value as NasSmbSpec['purpose'] })}>
        {Object.entries(PURPOSE).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select>
    </Field>
    <div className="row gap wrap">
      <label className="check"><input type="checkbox" checked={s.readonly} onChange={(e) => set({ readonly: e.target.checked })} /> Read only</label>
      <label className="check"><input type="checkbox" checked={s.browsable} onChange={(e) => set({ browsable: e.target.checked })} /> Listed when people browse the NAS</label>
      <label className="check"><input type="checkbox" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
    </div>
    <p className="muted small">Who may open it: the users and permissions on the NAS. Set them in the TrueNAS web interface.</p>
  </>
}
