import { useState } from 'react'
import { api } from '../api'
import { Icon } from '../components/icons'
import { ErrorBox, Field, ListInput, Modal } from '../components/ui'
import { go } from '../router'
import type { MachineItem } from './machineItems'

export type BulkAction = 'start' | 'shutdown' | 'updates' | 'configure'

const ACTION: Record<BulkAction, { label: string; icon: string; text: string }> = {
  start: { label: 'Start', icon: 'play', text: 'Proxmox starts these machines, one after the other.' },
  shutdown: { label: 'Shut down', icon: 'power', text: 'Each guest is asked to shut down cleanly, one after the other. Services on them stop.' },
  updates: { label: 'Check for updates', icon: 'updates', text: 'Proxer reads the pending updates of each machine. It installs nothing.' },
  configure: { label: 'Roll out software', icon: 'wrench', text: 'Runs all modules of each machine and changes what differs.' },
}

const reachable = (m: MachineItem) => (m.host ? m.host.connection.connected && m.state === 'up' : m.st?.status === 'running')

/** Why an action does not fit a machine right now, in a few words; null when it does. */
function unfit(m: MachineItem, action: BulkAction): string | null {
  if (action === 'start' || action === 'shutdown') {
    if (m.kind === 'host') return 'a physical host, Proxer cannot switch it'
    if (!m.st?.found) return 'not on Proxmox, or its state is unknown'
    if (action === 'start') return m.st.status === 'running' ? 'runs already' : null
    return m.st.status === 'running' ? null : 'does not run'
  }
  if (m.vm?.vm.appliance) return 'an appliance, Proxer does not log in to it'
  if (!reachable(m)) return m.kind === 'host' ? 'not connected' : 'does not run, or its state is unknown'
  // a run over machines leaves these alone, whatever their state is
  if (action === 'updates' && m.vm && !m.vm.vm.started) return 'its spec says stopped'
  if (action === 'updates' && m.host && !m.host.host.enabled) return 'disabled'
  if (action === 'configure' && m.modules.length + m.baseline.length === 0) return 'has no modules'
  return null
}

/** What can be done with the ticked machines. The run goes over all of them; `tags`: the account may change tags. */
export function BulkBar({ picked, tags, onClear, onTagged, onRemove }: {
  picked: MachineItem[]; tags: boolean; onClear: () => void; onTagged: () => void
  /** opens the question before the ticked machines leave the spec; undefined when none of them can */
  onRemove?: () => void
}) {
  const [open, setOpen] = useState<BulkAction | 'tags' | null>(null)
  return (
    <div className="bulk-bar" role="region" aria-label="Actions for the selected machines">
      <strong role="status">{picked.length} selected</strong>
      {(Object.keys(ACTION) as BulkAction[]).map((a) => {
        const fits = picked.some((m) => !unfit(m, a))
        return <button key={a} className="small" disabled={!fits} title={fits ? ACTION[a].text : 'Fits none of the selected machines'} onClick={() => setOpen(a)}><Icon name={ACTION[a].icon} />{ACTION[a].label}…</button>
      })}
      {tags && <button className="small" onClick={() => setOpen('tags')}><Icon name="edit" />Tags…</button>}
      {onRemove && <button className="small" title="Take them out of the spec. They stay on Proxmox until a rollout destroys them." onClick={onRemove}><Icon name="trash" />Remove…</button>}
      <button className="small" onClick={onClear}><Icon name="x" />Clear selection</button>
      {open === 'tags' ? <TagsDialog picked={picked} onClose={() => setOpen(null)} onDone={() => { setOpen(null); onTagged() }} />
        : open && <RunDialog action={open} picked={picked} onClose={() => setOpen(null)} />}
    </div>
  )
}

function RunDialog({ action, picked, onClose }: { action: BulkAction; picked: MachineItem[]; onClose: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { label, text } = ACTION[action]
  const fit = picked.filter((m) => !unfit(m, action))
  const left = picked.filter((m) => unfit(m, action))
  const differs = action === 'start' ? fit.filter((m) => m.vm && !m.vm.vm.started) : action === 'shutdown' ? fit.filter((m) => m.vm?.vm.started) : []
  const run = async () => {
    setBusy(true); setError(null)
    const machines = fit.map((m) => m.name)
    try {
      const j = action === 'start' || action === 'shutdown' ? await api.startJob('power', null, { machines, action }) : await api.startJob(action, null, { machines })
      go(`/jobs/${j.id}`)
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal className="narrow" title={`${label}: ${fit.length} ${fit.length === 1 ? 'machine' : 'machines'}`} onClose={onClose}>
      <div className="stack">
        <ErrorBox error={error} />
        <p>{text} All in one run; a machine that fails does not hold back the others.</p>
        <p><strong>{fit.map((m) => m.name).join(', ') || 'None of them'}</strong></p>
        {left.length > 0 && <div className="small muted">Left out:<ul className="plain-list">{left.map((m) => <li key={m.name}>{m.name}: {unfit(m, action)}</li>)}</ul></div>}
        {differs.length > 0 && (
          <p className="warn small"><Icon name="alert" size={13} /><span>The spec of {differs.map((m) => m.name).join(', ')} says <code>started: {String(action !== 'start')}</code>. It stays so:
            this shows as drift, and the next rollout {action === 'start' ? 'stops them again' : 'starts them again'}.</span></p>
        )}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className={action === 'shutdown' ? 'danger' : 'primary'} disabled={busy || !fit.length} onClick={run}>{label}</button>
      </div>
    </Modal>
  )
}

function TagsDialog({ picked, onClose, onDone }: { picked: MachineItem[]; onClose: () => void; onDone: () => void }) {
  const [add, setAdd] = useState<string[]>([])
  const [remove, setRemove] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const have = [...new Set(picked.flatMap((m) => m.tags))].sort()
  const both = add.find((t) => remove.includes(t))
  const save = async () => {
    setBusy(true); setError(null)
    try { await api.tagMachines(picked.map((m) => m.name), add, remove); onDone() } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal className="narrow" title={`Tags of ${picked.length} ${picked.length === 1 ? 'machine' : 'machines'}`} onClose={onClose}>
      <form onSubmit={(e) => { e.preventDefault(); void save() }}>
        <div className="stack">
          <ErrorBox error={error} />
          <Field label="Add" hint="Comma separated. A machine that has a tag already keeps it."><ListInput value={add} placeholder="prod" onChange={setAdd} /></Field>
          {have.length > 0 && (
            <fieldset className="field bulk-tags"><legend className="field-label">Remove</legend>
              {have.map((t) => <label key={t} className="check"><input type="checkbox" checked={remove.includes(t)} onChange={(e) => setRemove(e.target.checked ? [...remove, t] : remove.filter((x) => x !== t))} />
                <span>#{t} <span className="muted small">on {picked.filter((m) => m.tags.includes(t)).length} of {picked.length}</span></span></label>)}
            </fieldset>
          )}
          {both && <p className="warn small">#{both} is in both lists.</p>}
          <p className="muted small">One commit for all. Jobs that pick machines by tag use the new tags at once; Proxmox shows them after the next rollout.</p>
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={busy || !!both || add.length + remove.length === 0}>Save & commit</button>
        </div>
      </form>
    </Modal>
  )
}
