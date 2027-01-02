import { useEffect, useState, type FormEvent } from 'react'
import { api } from '../api'
import { go } from '../router'
import type { MachineRef } from '../types'
import { hostKind, type UpdateRow } from '../updateList'
import { Icon } from './icons'
import { ErrorBox, Field, Modal } from './ui'

/** One run per dialog: it starts once, and the page goes to it. */
function useStart() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const start = async (target: string | null, options: Record<string, unknown>) => {
    if (busy) return
    setBusy(true); setError(null)
    try {
      const j = await api.startJob('upgrade', target, { apt: false, docker: false, ...options })
      go(`/jobs/${j.id}`)
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return { busy, error, start }
}

function Foot({ busy, label, ready = true, onClose }: { busy: boolean; label: string; ready?: boolean; onClose: () => void }) {
  return (
    <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
      <button type="button" onClick={onClose}>Cancel</button>
      {/* aria-disabled while starting, not disabled: a disabled button drops the keyboard focus */}
      <button className={busy ? 'danger starting' : 'danger'} disabled={!ready} aria-disabled={busy || undefined}>
        <span className="swap-label" data-other={busy ? label : 'Starting…'}><span><Icon name="reboot" />{busy ? 'Starting…' : label}</span></span>
      </button>
    </div>
  )
}

/** Restarts one machine in any case, also when it does not ask for it itself (a newer kernel on Debian). */
export function RebootDialog({ machine, reason, onClose }: { machine: MachineRef; reason: string | null; onClose: () => void }) {
  const { busy, error, start } = useStart()
  const [endpoint, setEndpoint] = useState<string>()
  const physical = machine.kind === 'host'
  // who may not read the settings gets the careful words
  useEffect(() => { if (physical) api.settings().then((s) => setEndpoint(s.proxmox_endpoint)).catch(() => {}) }, [physical])
  const { proxmox, ours } = hostKind(machine, endpoint)
  const submit = (e: FormEvent) => { e.preventDefault(); void start(machine.name, { force_reboot: true }) }
  return (
    <Modal className="upd-modal" title={`Reboot ${machine.name}?`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        {reason && <p>{reason}.</p>}
        {physical
          ? <div className="warn"><strong>{proxmox ? 'This is a Proxmox host: every VM and container on it goes down with it.' : 'This is a physical host: everything that runs on it goes down with it.'}</strong>
              {proxmox && ' Only those set to start at boot come back by themselves.'}
              {' '}{ours ? 'Proxer works with Proxmox on this host, so it most likely runs there and goes down as well.' : 'If Proxer itself runs on it, Proxer goes down as well.'}
              {' '}This run then ends as interrupted: check {machine.name} for updates again once Proxer is back.</div>
          : <p>Its services are interrupted until it is back, usually for a minute or two.</p>}
        <p className="muted small">Installs nothing. The run waits until {machine.name} is back and checks it again.</p>
        <ErrorBox error={error} />
        <Foot busy={busy} label="Reboot" onClose={onClose} />
      </form>
    </Modal>
  )
}

/** Restarts several machines one after the other, as a staged run. `rows`: those that need it; `hosts`: physical hosts that are left out. */
export function RebootAllDialog({ rows, hosts, onClose }: { rows: UpdateRow[]; hosts: string[]; onClose: () => void }) {
  const { busy, error, start } = useStart()
  const names = rows.map((x) => x.m.name)
  const [pilot, setPilot] = useState(names[0])
  const [seconds, setSeconds] = useState(120)
  const valid = Number.isInteger(seconds) && seconds >= 10 && seconds <= 1800
  const submit = (e: FormEvent) => {
    e.preventDefault()
    void start(null, { machines: names, pilot, health_timeout: seconds, reboot: true })
  }
  return (
    <Modal className="upd-modal" title={`Reboot ${names.length} machines?`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p>One after the other, each once the services of the one before are up again. The first failure stops the run. Services are interrupted while their machine restarts.</p>
        <ul className="plain-list small upd-reboots">{rows.map((x) => <li key={x.m.name}><strong>{x.m.name}</strong> <span className="muted">{x.reboot}</span></li>)}</ul>
        {hosts.length > 0 && <p className="muted small">Not in this run: {hosts.join(', ')}. Reboot a physical host on its own.</p>}
        <Field label="First machine" hint="A machine whose failure hurts least">
          <select value={pilot} onChange={(e) => setPilot(e.target.value)}>{names.map((n) => <option key={n}>{n}</option>)}</select>
        </Field>
        <Field label="Health check (seconds)" hint="Until its services are up again, 10 to 1800">
          <input type="number" min={10} max={1800} value={seconds} onChange={(e) => setSeconds(Number(e.target.value))} />
        </Field>
        <p className="muted small">Installs nothing. A machine that no longer needs a reboot by then is left running.</p>
        <ErrorBox error={error} />
        <Foot busy={busy} label={`Reboot ${pilot} first`} ready={valid} onClose={onClose} />
      </form>
    </Modal>
  )
}
