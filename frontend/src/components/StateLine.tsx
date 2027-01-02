import { useState } from 'react'
import { api } from '../api'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { go } from '../router'
import { stateLook } from '../states'
import { rebootDue, sentence } from '../todo'
import type { AppState, JobAction, MachineState, VM } from '../types'
import { PowerDialog } from './PowerDialog'
import { ErrorText, Led } from './ui'

/** The one state of a machine or an app: lamp and word, with the reason when there is something to know. A run that works on it is a
 *  link. Below it the reboot it waits for; `reboot` = false where a list of tasks beside it says so. */
export default function StateLine({ s, reason = true, reboot = true }: { s: MachineState | AppState; reason?: boolean; reboot?: boolean }) {
  const { tone, text } = stateLook(s), due = reboot ? rebootDue(s) : null
  return (
    <>
      <span className={`mrow-state ${tone}`} title={reason || s.state === 'restart' ? undefined : s.reason || undefined}><Led tone={tone} />
        <span>{s.busy ? <a href={`#/jobs/${s.busy.run}`}>{text}</a> : text}</span></span>
      {reason && !s.busy && s.reason && s.state !== 'changes' && s.state !== 'restart' && <span className="sub-line state-why" title={s.reason}>{s.reason}{s.run && <> <a className="text-link" href={`#/jobs/${s.run}`}>see the run</a></>}</span>}
      {due && <span className="badge warn" title={sentence(due.reason)}>reboot needed</span>}
      {due && reason && <span className="sub-line state-why" title={due.reason}>{sentence(due.reason)}</span>}
    </>
  )
}

/**
 * What to do about the state of a machine, as one button: go on with what did not finish, look at the rollout, try the login again,
 * reboot. Nothing for a machine that is ready or that a run works on. `spec`: the saved machine, for the question before a restart.
 */
export function NextStep({ s, spec, onSpecChange, small }: { s: MachineState; spec?: VM; onSpecChange?: () => void; small?: boolean }) {
  const { can } = useRole()
  const [busy, setBusy] = useState(false)
  const [asking, setAsking] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!s.next || s.busy || !can(s.name)) return null
  const start = async (action: JobAction) => {
    setBusy(true); setError(null)
    try { const j = await api.startJob(action, s.name, {}); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  const size = small ? 'small' : undefined
  const button = (label: string, title: string, onClick: () => void) => <button className={size} disabled={busy} title={title} aria-label={`${label}: ${s.name}`} onClick={onClick}>{label}</button>
  const link = (label: string, title: string, href: string) => <a className={small ? 'btn-link small' : 'btn-link'} title={title} aria-label={`${label}: ${s.name}`} href={href}>{label}</a>
  const page = machineHref(s.name, s.kind === 'host' ? 'host' : undefined)
  return (
    <>
      {s.next === 'continue' && button('Continue', 'Rolls it out again: what is done already stays, the rest is done now.', () => void start(s.kind === 'host' ? 'configure' : 'deploy'))}
      {s.next === 'rollout' && (s.kind === 'host' && s.state === 'new' ? link('Connect', 'Its bootstrap package and the connection check', page)
        : link('Roll out', 'Opens the plan. Starts nothing.', `#/rollout/${encodeURIComponent(s.name)}`))}
      {s.next === 'access' && (s.kind === 'host' ? link('Check connection', 'Its page has the connection check', page)
        : button('Try again', 'Logs in and compares the software. Changes nothing.', () => void start('check')))}
      {s.next === 'manage' && link('Hand over', 'Its page says what Proxer would change', page)}
      {s.next === 'remove' && link('Review', 'The rollout says what would be removed. Starts nothing.', '#/rollout')}
      {s.next === 'restart' && (spec ? button('Reboot…', 'Restarts the machine now, after a question', () => setAsking(true))
        : s.kind === 'host' ? link('Reboot…', 'The page Updates says what goes down with it, and asks before', '#/updates') : null)}
      {error && <span className="error inline" role="alert"><ErrorText error={error} /></span>}
      {asking && spec && <PowerDialog vm={spec} action="reboot" onClose={() => setAsking(false)} onSpecChange={onSpecChange ?? (() => {})} />}
    </>
  )
}
