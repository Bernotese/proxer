import { useEffect, useState } from 'react'
import { api } from '../api'
import { ErrorBox, Modal } from '../components/ui'
import { go, setFlash } from '../router'
import type { Usage } from '../types'
import { usageLabel } from '../usage'
import type { MachineItem } from './machineItems'
import { noteRemoval } from './rolloutHints'

/** Why a machine is not removed from here, in a few words; null when it can be. */
export function notRemovable(m: MachineItem, may: (name: string) => boolean): string | null {
  if (m.kind === 'host') return 'a physical host: remove it on its own page, which says what stays on it'
  if (!may(m.name)) return 'your account may not delete it'
  return null
}

/**
 * Takes machines out of the spec, one commit each, without leaving the list. Nothing is destroyed here: they stay on
 * Proxmox until a rollout of the infrastructure with "Allow destroying", and the dialog leads there.
 */
export default function RemoveMachines({ picked, may, onClose, onRemoved }: {
  picked: MachineItem[]; may: (name: string) => boolean; onClose: () => void; onRemoved: () => void
}) {
  const fit = picked.filter((m) => !notRemovable(m, may))
  const left = picked.filter((m) => notRemovable(m, may))
  const [usage, setUsage] = useState<Record<string, Usage['used_by']>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [gone, setGone] = useState<string[] | null>(null)
  const names = fit.map((m) => m.name).join('\n')
  useEffect(() => {
    let old = false
    // what still refers to them is good to know, and the removal does not depend on it
    names.split('\n').filter(Boolean).forEach((n) => api.usage('machine', n)
      .then((u) => { if (!old && u.used_by.length) setUsage((cur) => ({ ...cur, [n]: u.used_by })) }).catch(() => {}))
    return () => { old = true }
  }, [names])
  const many = fit.length !== 1
  const remove = async () => {
    setBusy(true); setError(null)
    const done: string[] = []
    try {
      for (const m of fit) { await api.deleteVm(m.name); done.push(m.name) }
    } catch (e) { setError(`${done.length ? `Removed ${done.join(', ')}. Then: ` : ''}${(e as Error).message}`) }
    setBusy(false)
    if (done.length) { setGone(done); onRemoved() }
  }
  const toRollout = () => {
    noteRemoval()
    setFlash(`${gone!.join(', ')} ${gone!.length === 1 ? 'was' : 'were'} removed from the spec. What is still on Proxmox is listed below as “destroy”: tick “Allow destroying”, then roll out. “Infrastructure only” is chosen, so no software runs on the other machines.`)
    go('/rollout')
  }
  if (gone) {
    return (
      <Modal className="narrow" title="Removed from the spec" onClose={onClose}>
        <div className="stack">
          <ErrorBox error={error} />
          <p><strong>{gone.join(', ')}</strong> {gone.length === 1 ? 'is' : 'are'} no longer in the spec. Nothing changed on Proxmox: a machine that exists there
            stays, with its disks, until a rollout of the infrastructure with “Allow destroying” ticked.</p>
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button onClick={onClose}>Close</button>
          <button className="primary" onClick={toRollout}>Review rollout</button>
        </div>
      </Modal>
    )
  }
  return (
    <Modal className="narrow" title={`Remove ${many ? `${fit.length} machines` : fit[0]?.name ?? 'machines'} from the spec`} onClose={() => { if (!busy) onClose() }}>
      <div className="stack">
        <ErrorBox error={error} />
        <p>{many ? 'Their spec files are' : 'Its spec file is'} deleted, one commit each. {many ? 'They stay' : 'It stays'} on Proxmox until a rollout of the infrastructure with
          “Allow destroying” ticked; only that deletes the machine and its disks.</p>
        <ul className="plain-list">
          {fit.map((m) => (
            <li key={m.name}><strong>{m.name}</strong>
              {usage[m.name] && <div className="small warn-text">Still used by: {usage[m.name].map((r) => `${usageLabel(r)}${r.how.length ? ` (${r.how.join(', ')})` : ''}`).join('; ')}</div>}
            </li>
          ))}
          {!fit.length && <li>None of them</li>}
        </ul>
        {left.length > 0 && <div className="small muted">Left out:<ul className="plain-list">{left.map((m) => <li key={m.name}>{m.name}: {notRemovable(m, may)}</li>)}</ul></div>}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button disabled={busy} onClick={onClose}>Cancel</button>
        <button className="danger" disabled={busy || !fit.length} onClick={remove}>{busy ? 'Removing…' : 'Remove from the spec'}</button>
      </div>
    </Modal>
  )
}
