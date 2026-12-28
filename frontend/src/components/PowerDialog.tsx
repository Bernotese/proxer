import { useState } from 'react'
import { api } from '../api'
import { nounOf } from '../pages/machineSteps'
import { go } from '../router'
import type { VM } from '../types'
import { Icon } from './icons'
import { ErrorText, Led, Modal } from './ui'

export type PowerAction = 'start' | 'shutdown' | 'stop' | 'reboot'
const POWER_WORD: Record<PowerAction, string> = { start: 'Start', shutdown: 'Shut down', stop: 'Stop', reboot: 'Reboot' }

/**
 * Asks before a power action and says what it does not do: the spec stays as it is. For start and
 * shutdown/stop it offers to write `started` into the spec too (PUT /api/vms/<name>), so the next deploy agrees.
 * These are two steps and the dialog reports them apart: the spec can be saved while the run did not start
 * (409, another run is in the way). Trying again then does only the step that is missing.
 */
export function PowerDialog({ vm, action, onClose, onSpecChange }: { vm: VM; action: PowerAction; onClose: () => void; onSpecChange: () => void }) {
  const [act, setAct] = useState<PowerAction>(action)
  const wantStarted = act === 'start'
  const differs = act !== 'reboot' && vm.started !== wantStarted
  const [alsoSpec, setAlsoSpec] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [failed, setFailed] = useState<{ step: 'save' | 'run'; message: string } | null>(null)
  const run = async () => {
    setBusy(true); setFailed(null)
    if (differs && alsoSpec && !saved) {
      // not saved means no power run either: the spec and the machine would disagree without a word
      try { await api.saveVm({ ...vm, started: wantStarted }) } catch (e) {
        setFailed({ step: 'save', message: (e as Error).message }); setBusy(false)
        return
      }
      setSaved(true); onSpecChange()
    }
    try {
      const j = await api.startJob('power', vm.name, { action: act })
      go(`/jobs/${j.id}`)
    } catch (e) { setFailed({ step: 'run', message: (e as Error).message }); setBusy(false) }
  }
  const word = POWER_WORD[act]
  return (
    <Modal className="narrow" title={`${word} ${vm.name}?`} onClose={onClose}>
      <div className="stack">
        {act !== 'start' && act !== 'reboot' && (
          <div className="segmented" role="radiogroup" aria-label="How to stop">
            <button className={act === 'shutdown' ? 'active' : ''} onClick={() => setAct('shutdown')} title="Ask the guest to shut down cleanly">Shut down</button>
            <button className={act === 'stop' ? 'active' : ''} onClick={() => setAct('stop')} title="Cut the power: unsaved data in the guest is lost">Stop (hard)</button>
          </div>
        )}
        <p>
          {act === 'reboot' ? 'The guest restarts now; services on it are interrupted.'
            : act === 'start' ? `The ${nounOf(vm)} is started on Proxmox now.`
              : act === 'stop' ? `The ${nounOf(vm)} is switched off at once, like pulling the plug.`
                : 'The guest is asked to shut down cleanly.'}
          {!saved && ' This is a one-off action: the spec is not changed.'}
        </p>
        {differs && !saved && (
          <>
            <p className="warn small">
              <Icon name="alert" size={13} />
              <span>The spec says <code>started: {String(vm.started)}</code>, so the machine will show as “should be {vm.started ? 'running' : 'stopped'}”, count as drift,
                and the next “Roll out” or “Infrastructure only” will {vm.started ? 'start it again' : 'stop it again'}.</span>
            </p>
            <label className="check">
              <input type="checkbox" checked={alsoSpec} onChange={(e) => setAlsoSpec(e.target.checked)} />
              <span>Also set <code>started: {String(wantStarted)}</code> in the spec (one commit)</span>
            </label>
          </>
        )}
        {(saved || failed) && (
          <div className="stack small">
            {saved && <p data-step="save" role="status"><Led tone="ok" label="done" /> Spec saved: it now says <code>started: {String(wantStarted)}</code> (one commit).</p>}
            {failed?.step === 'save' && (
              <p data-step="save" role="alert"><Led tone="bad" label="failed" /> Spec not saved: <ErrorText error={failed.message} /> No run was started, the machine is as it was.</p>
            )}
            {failed?.step === 'run' && (
              <p data-step="run" role="alert"><Led tone="bad" label="failed" /> Run not started: <ErrorText error={failed.message} />
                {saved && <> The machine itself is unchanged; “{word} again” starts only the run.</>}</p>
            )}
            {busy && saved && <p data-step="run"><Led tone="busy" label="in progress" /> Starting the run…</p>}
          </div>
        )}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>{saved ? 'Close' : 'Cancel'}</button>
        <button className={act === 'start' ? 'primary' : 'danger'} disabled={busy} onClick={run}>{failed ? `${word} again` : word}</button>
      </div>
    </Modal>
  )
}
