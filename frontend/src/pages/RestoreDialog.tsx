import { useState } from 'react'
import { api } from '../api'
import { fmtBytes } from '../components/LiveStatus'
import { ErrorBox, Field, Modal } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import type { BackupMachine } from '../types'
import { ago, when } from './jobUtils'

/** Put a machine back to one of its backups. It overwrites the machine, so the name has to be typed. */
export function RestoreDialog({ machine, backup, onClose }: { machine: BackupMachine; backup?: string; onClose: () => void }) {
  const usable = machine.backups.filter((b) => b.verified !== 'failed')
  const [volid, setVolid] = useState(backup ?? usable[0]?.volid ?? '')
  const [save, setSave] = useState(true)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const chosen = usable.find((b) => b.volid === volid)
  const ready = !!volid && typed.trim() === machine.name
  const start = async () => {
    if (busy || !ready) return  // Enter in the field gets here too
    setBusy(true); setError(null)
    try {
      const job = await api.startJob('vm-restore', machine.name, { backup: volid, save, allow_overwrite: true })
      go(`/jobs/${job.id}`)
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal title={`Restore ${machine.name}`} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void start() }}>
        <Field label="Backup" hint={usable.length < machine.backups.length ? 'Damaged backups are not offered.' : undefined}>
          <select value={volid} onChange={(e) => setVolid(e.target.value)}>
            {usable.map((b) => <option key={b.volid} value={b.volid}>{when(b.time)}{b.size ? ` · ${fmtBytes(b.size)}` : ''} · {b.storage}{b.notes && b.notes !== machine.name ? ` · ${b.notes}` : ''}</option>)}
          </select>
        </Field>
        {chosen && <p>The machine goes back to its state of <strong>{ago(chosen.time)}</strong>. What was written to it since then is gone from it, and so are its snapshots in Proxmox. It is off until the restore is done.</p>}
        <div className="stack tight">
          <label className="check"><input type="checkbox" checked={save} onChange={(e) => setSave(e.target.checked)} /> Back up the current state first</label>
          <p className={`small ${save ? 'muted' : 'warn-text'}`}>{save ? 'You can go back to it the same way. If this backup fails, nothing is overwritten.' : 'The current state cannot be brought back. Only for a machine that is broken anyway.'}</p>
        </div>
        <Field label={`Type ${machine.name} to confirm`}><input value={typed} autoComplete="off" spellCheck={false} onChange={(e) => setTyped(e.target.value)} /></Field>
        <ErrorBox error={error} />
        <div className="row gap modal-foot"><button type="button" onClick={onClose}>Cancel</button>
          {/* aria-disabled while starting, not disabled: a disabled button drops the keyboard focus */}
          <button className={busy ? 'danger starting' : 'danger'} disabled={!busy && !ready} aria-disabled={busy || undefined}>
            <span className="swap-label" data-other={busy ? 'Restore' : 'Starting…'}><span><Icon name="disc" />{busy ? 'Starting…' : 'Restore'}</span></span>
          </button>
        </div>
      </form>
    </Modal>
  )
}
