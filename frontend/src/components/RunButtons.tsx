import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { Icon } from './icons'
import { ErrorText } from './ui'
import { useRole } from '../me'
import { useOpenChanges } from '../openChanges'

/**
 * Without `target`: "Check drift", a read-only run over every machine. What is to be rolled out on all of them says
 * the bar on top of the page (OpenChangesBar), with the button to the rollout page.
 * With `target`: "Review rollout" of that machine, only while it has something to roll out (or while that is not
 * known). It opens the rollout page, where plan, apply, configure and deploy live, and starts nothing.
 */
export default function RunButtons({ target }: { target?: string }) {
  const [error, setError] = useState<string | null>(null)
  const { canWrite } = useRole()
  const open = useOpenChanges()
  const due = !!target && (!open || open.machines.some((m) => m.name === target))
  const drift = async () => {
    setError(null)
    try { const job = await api.startJob('drift', null, { guests: true }); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="row gap">
      {!target && canWrite && <button title="Check drift on all machines: compare Proxmox and the guests with the spec. Changes nothing." onClick={drift}><Icon name="eye" />Check drift</button>}
      {due && <button aria-label={`Review rollout of ${target}`}
        title={`Review rollout of ${target}: open the plan for Proxmox and the modules for the guests. Opening it changes nothing${canWrite ? '; apply, configure or deploy start from there' : ''}.`}
        onClick={() => go(`/rollout/${encodeURIComponent(target)}`)}>
        <Icon name="play" /> Review rollout
      </button>}
      {error && <span className="error inline" role="alert"><ErrorText error={error} /></span>}
    </div>
  )
}
