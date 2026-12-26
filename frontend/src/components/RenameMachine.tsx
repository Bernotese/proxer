import { useState } from 'react'
import { api } from '../api'
import { machineHref } from '../machines'
import { NAME_OK } from '../pages/machineSteps'
import { go } from '../router'
import type { RenameResult } from '../types'
import { ErrorBox, Field, Modal } from './ui'

/**
 * Gives a machine another name. The server changes everything in one commit and starts the run for Proxmox and DNS.
 * What it cannot change (a free text with the old name) is listed before the run is opened. `onRenamed`: the old name is
 * gone, whatever is done next.
 */
export default function RenameMachine({ name, kind, onClose, onRenamed }: { name: string; kind: 'vm' | 'container' | 'host'; onClose: () => void; onRenamed?: (to: string) => void }) {
  const [to, setTo] = useState(name)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<RenameResult | null>(null)
  const bad = to !== name && !NAME_OK.test(to)
  const close = () => { if (!busy) onClose() }  // the answer has to find somebody: it may name what is left to do
  const next = (r: RenameResult) => go(r.run ? `/jobs/${r.run.id}` : machineHref(to, kind).slice(1))
  const rename = async () => {
    if (busy || bad || to === name) return
    setBusy(true); setError(null)
    try {
      const r = await api.renameMachine(name, to)
      onRenamed?.(to)
      if (r.mentions.length) setDone(r); else next(r)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  if (done) return (
    <Modal className="narrow" title={`${name} is now ${to}`} onClose={() => next(done)}>
      <div className="stack">
        <p>These texts still have the old name. Proxer cannot know whether they mean this machine, so it left them alone:</p>
        <ul className="plain-list">{done.mentions.map((m) => <li key={m}><code>{m}</code></li>)}</ul>
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button className="primary" onClick={() => next(done)}>{done.run ? 'Open the run' : 'Open the machine'}</button>
      </div>
    </Modal>
  )
  return (
    <Modal className="narrow" title={`Rename ${name}`} onClose={close}>
      <form onSubmit={(e) => { e.preventDefault(); void rename() }}>
        <div className="stack">
          <ErrorBox error={error} />
          <Field label="New name" hint={bad ? 'Lowercase letters, digits and hyphens; starts with a letter, ends with a letter or digit.' : undefined}>
            <input value={to} autoFocus disabled={busy} aria-invalid={bad} onChange={(e) => setTo(e.target.value.trim().toLowerCase())} />
          </Field>
          <p>Its file, the jobs, apps and connections that name it, its secrets with their approvals and its machine groups change in one commit.
            {kind === 'host' ? ' Then a run moves its DNS records.' : ` Then a run gives the ${kind === 'container' ? 'container' : 'VM'} the new name on Proxmox and moves its DNS records.`}</p>
          <p className="muted small">{kind === 'host' ? 'The host name in the system itself stays as it is.' : 'The host name inside changes with the next restart.'} A program that goes by the host name, such as a backup, may start anew. If something interrupts the rename, start it again: it goes on where it stopped.</p>
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button type="button" disabled={busy} onClick={close}>Cancel</button>
          <button type="submit" className="primary" disabled={busy || bad || !to || to === name}>{busy ? 'Renaming…' : 'Rename'}</button>
        </div>
      </form>
    </Modal>
  )
}
