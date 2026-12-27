import { useEffect, useState } from 'react'
import { api } from '../api'
import { useRole } from '../me'
import { addModulePath } from '../machines'
import { baseId } from '../modules'
import { go } from '../router'
import { ErrorBox, Modal } from './ui'

type Row = { name: string; kind: 'vm' | 'host'; has: boolean; why: string | null }

/**
 * From a module to a machine: pick the machine, and its editor opens on the modules with this one ticked. Nothing
 * is saved here: the values are filled in there, and the save is the editor's.
 */
export default function AddToMachine({ module, onClose }: { module: { id: string; name: string }; onClose: () => void }) {
  const { can } = useRole()
  const [rows, setRows] = useState<Row[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [picked, setPicked] = useState('')
  const [filter, setFilter] = useState('')
  useEffect(() => {
    Promise.all([api.vms(), api.hosts()]).then(([vms, { hosts }]) => setRows([
      ...vms.map(({ vm, modules_effective: m }) => ({
        name: vm.name, kind: 'vm' as const, has: !!m?.some((x) => baseId(x.id) === module.id),
        why: vm.appliance ? 'an appliance: Proxer installs nothing on it' : null,
      })),
      ...hosts.map(({ host, modules_effective: m }) => ({ name: host.name, kind: 'host' as const, has: !!m?.some((x) => baseId(x.id) === module.id), why: null })),
    ])).catch((e) => setError(e.message))
  }, [module.id])
  const mine = (rows ?? []).filter((r) => can(r.name))
  const shown = mine.filter((r) => r.name.includes(filter.trim().toLowerCase()))
  const target = shown.find((r) => r.name === picked)
  const open = () => { if (target) { onClose(); go(addModulePath(target.kind, target.name, module.id)) } }
  return (
    <Modal title={`Add ${module.name} to a machine`} onClose={onClose}>
      <ErrorBox error={error} />
      {!rows && !error && <p className="muted">Loading…</p>}
      {rows && mine.length === 0 && <p className="muted">There is no machine yet. <a href="#/vms/new">Create one</a>, then add the module there.</p>}
      {mine.length > 0 && <>
        <p className="muted small">The machine opens on its modules with {module.name} ticked. You fill in its values there and save; the next rollout installs it.</p>
        {mine.length > 8 && <input className="filter" placeholder="Filter machines…" aria-label="Filter machines" value={filter} onChange={(e) => setFilter(e.target.value)} />}
        <fieldset className="choices">
          <legend>Machine</legend>
          {shown.map((r) => (
            <label key={`${r.kind}/${r.name}`} className={picked === r.name ? 'choice picked' : 'choice'}>
              <input type="radio" name="machine" checked={picked === r.name} disabled={r.has || !!r.why} onChange={() => setPicked(r.name)} />
              <span><span className="mono">{r.name}</span>{r.kind === 'host' && <span className="muted small"> hardware</span>}
                {(r.has || r.why) && <span className="choice-note">{r.has ? 'runs it already' : r.why}</span>}</span>
            </label>
          ))}
          {shown.length === 0 && <p className="muted small">No machine matches.</p>}
        </fieldset>
      </>}
      <div className="row gap modal-foot">
        <span className="grow" />
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={!target} onClick={open}>Open its modules</button>
      </div>
    </Modal>
  )
}
