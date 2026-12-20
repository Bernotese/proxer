import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { Icon } from './icons'
import { ErrorText } from './ui'
import { useRole } from '../me'

/**
 * The way into a rollout. Plan, apply, configure and deploy all live on the rollout page, which shows
 * the stages (spec → Proxmox → guests → verify) each of them runs before anything starts.
 * "Review rollout" is a preview: it opens that page and starts nothing. "Check drift" is a read-only run.
 * Without `target` both cover every machine, and their tooltips say so.
 * `quiet`: the view has another main action (a save button), so this one is not the primary button.
 */
export default function RunButtons({ target, quiet }: { target?: string; quiet?: boolean }) {
  const [error, setError] = useState<string | null>(null)
  const { canWrite } = useRole()
  const scope = target ?? 'all machines'
  const drift = async () => {
    setError(null)
    try { const job = await api.startJob('drift', null, { guests: true }); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="row gap">
      {!target && canWrite && <button title="Check drift on all machines: compare Proxmox and the guests with the spec. Changes nothing." onClick={drift}>Check drift</button>}
      <button className={quiet ? undefined : 'primary'} aria-label={`Review rollout of ${scope}`}
        title={`Review rollout of ${scope}: open the plan for Proxmox and the modules for the guests. Opening it changes nothing${canWrite ? '; apply, configure or deploy start from there' : ''}.`}
        onClick={() => go(target ? `/rollout/${encodeURIComponent(target)}` : '/rollout')}>
        <Icon name="play" /> Review rollout
      </button>
      {error && <span className="error inline" role="alert"><ErrorText error={error} /></span>}
    </div>
  )
}
