import { useEffect, useMemo, useState } from 'react'
import { plural } from '../hub'
import { api, type ApiError } from '../api'
import DocsLink from '../components/DocsLink'
import { Badge, Card, Empty, ErrorBox, Led, ReadOnlyNote } from '../components/ui'
import { FoldRow } from '../components/StateList'
import { Icon } from '../components/icons'
import { go, setFlash } from '../router'
import { useRole } from '../me'
import type { ImportCandidate, ImportEntry } from '../types'

/**
 * #/import: take VMs and containers that already exist on Proxmox into the spec. Three steps: pick, review what would be
 * written (and what a spec cannot hold), confirm. The import writes files only; nothing on Proxmox changes.
 */
export default function ImportVms({ pick }: { pick?: number }) {
  const [rows, setRows] = useState<ImportCandidate[] | null>(null)
  const [picked, setPicked] = useState<Set<number>>(new Set(pick ? [pick] : []))
  const [names, setNames] = useState<Record<number, string>>({})
  const [preview, setPreview] = useState<ImportEntry[] | null>(null)
  const [unfolded, setUnfolded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { canWrite, role } = useRole()

  const read = () => api.importCandidates().then((r) => {
    setRows(r.vms)
    setPicked((p) => new Set([...p].filter((id) => r.vms.some((v) => v.vmid === id && v.importable))))
  }).catch((e) => setError((e as Error).message))
  const load = () => { setError(null); read() }
  useEffect(() => { read() }, [])

  const importable = useMemo(() => (rows ?? []).filter((r) => r.importable), [rows])
  // what Proxer has already is not what somebody looks for here
  const known = (rows ?? []).filter((r) => r.managed_by), others = (rows ?? []).filter((r) => !r.managed_by)
  const toggle = (vmid: number) => setPicked((p) => { const n = new Set(p); if (n.has(vmid)) n.delete(vmid); else n.add(vmid); return n })
  const ids = [...picked].sort((a, b) => a - b)

  const review = async (withNames = names) => {
    setBusy(true); setError(null)
    try { setPreview((await api.importPreview(ids, withNames)).vms) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const rename = (vmid: number, name: string) => setNames((n) => ({ ...n, [vmid]: name }))
  const conflicts = (preview ?? []).filter((e) => e.conflicts.length > 0)
  const doImport = async () => {
    if (!preview) return
    setBusy(true); setError(null)
    try {
      const r = await api.importVms(ids, names)
      const unmanaged = r.vms.filter((e) => !e.tagged).length
      setFlash(`Imported ${r.imported.join(', ')} from Proxmox. Nothing was changed on Proxmox.${unmanaged ? ` ${unmanaged === 1 ? 'It is' : 'They are'} read-only for Proxer (“not managed”) until an admin opens the machine and lets Proxer manage it there.` : ''}`)
      go('/rollout')
    } catch (e) {
      // 409: something changed since the preview (a name taken, a VM gone); show the fresh preview
      if ((e as ApiError).status === 409) await review()
      setError((e as Error).message)
    } finally { setBusy(false) }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <a className="muted small" href="#/machines">← Machines</a>
          <h1>Import from Proxmox</h1>
          <p className="muted">Takes machines that already exist into the workspace. Nothing changes on Proxmox. <DocsLink to="import" /></p>
        </div>
        {!preview && <button onClick={load}><Icon name="loop" /> Refresh</button>}
      </header>
      <ErrorBox error={error} />
      {!canWrite && <ReadOnlyNote role={role} what="importing needs the operator or admin role" />}
      {!rows && !error && <p className="muted">Reading Proxmox…</p>}

      {rows && !preview && (
        <Card title="1. Pick the machines" actions={<span className="muted small">{importable.length} to import</span>}>
          <p className="muted small">One is missing? <a href="#/machines">Machines</a> says what Proxmox shows to Proxer. A machine Proxer shall change belongs into its pool (Datacenter &gt; Pools &gt; proxer &gt; Members).</p>
          {rows.length === 0
            ? <Empty title="Nothing found">Proxmox shows no VM or container to Proxer’s API token.</Empty>
            : (
              <div className="table-wrap"><table className="table">
                <thead><tr><th><span className="sr-only">Select or open</span></th><th>ID</th><th>Type</th><th>Name on Proxmox</th><th>Node</th><th>State</th><th>CPU / memory</th><th>Tags</th><th>In the spec</th></tr></thead>
                <tbody>
                  {[...others, ...(unfolded ? [null, ...known] : known.length ? [null] : [])].map((r) => r === null
                    ? <FoldRow key="known" cols={9} open={unfolded} onToggle={() => setUnfolded(!unfolded)}>{known.length} in Proxer already</FoldRow> : (
                    <tr key={r.vmid} className={r.importable ? undefined : 'muted'}>
                      <td><input type="checkbox" aria-label={`Import ${r.type === 'lxc' ? 'container' : 'VM'} ${r.vmid} ${r.name}`} disabled={!r.importable || !canWrite} checked={picked.has(r.vmid)} onChange={() => toggle(r.vmid)} /></td>
                      <td className="mono">{r.vmid}</td>
                      <td className="small">{r.type === 'lxc' ? 'container' : 'VM'}</td>
                      <td><code>{r.name || '—'}</code></td>
                      <td>{r.node}</td>
                      <td><span className="row gap center"><Led tone={r.status === 'running' ? 'ok' : 'off'} />{r.status}</span></td>
                      <td className="small">{r.cores ?? '—'} vCPU · {r.memory_mb} MB</td>
                      <td className="small">{r.tags.join(', ') || '—'}</td>
                      <td className="small">{r.managed_by ? <a href={`#/vms/${encodeURIComponent(r.managed_by)}`}>{r.managed_by}</a> : r.importable ? <Badge>not in the spec</Badge> : r.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
          <div className="row gap" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
            <button className="primary" disabled={!ids.length || busy || !canWrite} onClick={() => review()}>{busy ? 'Reading…' : `Preview ${ids.length || ''} import${ids.length === 1 ? '' : 's'}`}</button>
          </div>
        </Card>
      )}

      {preview && (
        <div className="stack">
          <Card title="2. Review what would be written">
            <p className="muted small">Each machine becomes <code>vms/&lt;name&gt;.yaml</code>. What a spec cannot hold is listed and stays on Proxmox as it is.</p>
            <div className="stack">
              {preview.map((e) => <Entry key={e.vmid} e={e} name={names[e.vmid] ?? e.name} onRename={(n) => rename(e.vmid, n)} onApply={() => review()} busy={busy} />)}
            </div>
          </Card>
          <Card title="3. Confirm">
            <div className="warn stack-tight" role="note">
              <span><strong>The import does not change the machines.</strong> Without Proxer’s tag they are “not managed”, and Proxer only reads them.</span>
              <span>An admin hands a machine over on its page. From then on the plan may propose changes, but never a replace. <DocsLink to="manage" /></span>
            </div>
            {conflicts.length > 0 && <p className="bad-text" role="alert">{conflicts.length === 1 ? '1 machine' : `${conflicts.length} machines`} cannot be imported as {conflicts.length === 1 ? 'it is' : 'they are'}. Fix the name or go back and unpick them; nothing is written while a conflict is open.</p>}
            <div className="row gap" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
              <button onClick={() => { setPreview(null); setError(null) }}>Back</button>
              <button className="primary" disabled={busy || conflicts.length > 0 || !canWrite} onClick={doImport}>{busy ? 'Working…' : `Import ${preview.length} machine${preview.length === 1 ? '' : 's'} into the spec`}</button>
            </div>
          </Card>
        </div>
      )}
    </>
  )
}

function Entry({ e, name, onRename, onApply, busy }: { e: ImportEntry; name: string; onRename: (n: string) => void; onApply: () => void; busy: boolean }) {
  const vm = e.vm
  const ct = vm?.type === 'container'
  const noun = ct ? 'Container' : 'VM'
  const bad = e.conflicts.length > 0
  return (
    <section className="card" aria-label={`${noun} ${e.vmid}`}>
      <header className="card-head">
        <h2><span className="row gap center"><Led tone={bad ? 'bad' : 'ok'} /><span className="mono">#{e.vmid}</span> {e.proxmox_name || '(no name)'}</span></h2>
        <div className="card-actions">{e.tagged ? <Badge tone="warn" title="Carries Proxer’s tag already: managed right after the import">managed after import</Badge> : <Badge>read-only after import</Badge>}</div>
      </header>
      {bad && <ul className="bad-text small" role="alert">{e.conflicts.map((c, i) => <li key={i}>{c}</li>)}</ul>}
      <div className="row gap center wrap" style={{ marginBottom: 8 }}>
        <label className="row gap center"><span className="muted small">Machine name</span>
          <input value={name} placeholder={e.suggested_name} onChange={(ev) => onRename(ev.target.value.toLowerCase())} onKeyDown={(ev) => { if (ev.key === 'Enter') onApply() }} />
        </label>
        {name !== e.name && <button disabled={busy} onClick={onApply}>Check name</button>}
        {e.suggested_name && name !== e.suggested_name && bad && <button disabled={busy} onClick={() => onRename(e.suggested_name)}>Use “{e.suggested_name}”</button>}
      </div>
      {vm && (
        <div className="table-wrap"><table className="table">
          <tbody>
            <tr><th>{noun} ID / node</th><td className="mono">{vm.vmid} on {vm.node}</td></tr>
            <tr><th>CPU / memory</th><td>{vm.cores} vCPU · {vm.memory_mb} MB</td></tr>
            <tr><th>{ct ? 'Root disk' : 'Boot disk'}</th><td>{vm.disk.size_gb} GB on <code>{vm.disk.storage ?? '?'}</code></td></tr>
            {(vm.container?.volumes ?? []).map((v) => <tr key={v.mount}><th>Volume</th><td>{v.size_gb} GB on <code>{v.storage ?? '?'}</code> at <code>{v.mount}</code></td></tr>)}
            {vm.networks.map((n, i) => (
              <tr key={i}><th>net{i}</th><td className="small">bridge <code>{n.bridge}</code>{n.vlan ? <> · VLAN {n.vlan}</> : null} · MAC <code>{n.mac ?? '—'}</code> · {n.mode === 'static' ? <>{n.address}{n.gateway ? ` via ${n.gateway}` : ''}</> : 'DHCP'}{n.firewall ? ' · firewall' : ''}</td></tr>
            ))}
            <tr><th>User / SSH keys</th><td className="small"><code>{vm.user}</code> · {plural(vm.ssh_keys.length, 'key')}</td></tr>
            <tr><th>Tags</th><td className="small">{vm.tags.join(', ') || '—'}</td></tr>
            <tr><th>State</th><td className="small">{vm.started ? 'running' : 'stopped'}{vm.on_boot ? ' · starts with the host' : ''}</td></tr>
          </tbody>
        </table></div>
      )}
      {e.unmapped.length > 0 && (
        <>
          <p className="muted small" style={{ margin: '10px 0 4px' }}>Not mapped, missing, or good to know:</p>
          <ul className="small">{e.unmapped.map((u, i) => <li key={i}>{u}</li>)}</ul>
        </>
      )}
    </section>
  )
}
