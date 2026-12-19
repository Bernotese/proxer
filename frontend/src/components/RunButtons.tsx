import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { Icon } from './icons'
import { ErrorText } from './ui'
import { useRole } from '../me'

/**
 * The way into a rollout. Plan, apply, configure and deploy all live on the rollout page, which shows
 * the stages (spec → Proxmox → guests → verify) each of them runs before anything starts.
 * `quiet`: the view has another main action (a save button), so this one is not the primary button.
 */
export default function RunButtons({ target, quiet }: { target?: string; quiet?: boolean }) {
  const [error, setError] = useState<string | null>(null)
  const { canWrite } = useRole()
  const drift = async () => {
    setError(null)
    try { const job = await api.startJob('drift', null, { guests: true }); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="row gap">
      {!target && canWrite && <button title="Drift check: compare Proxmox and the guests with the spec (changes nothing)" onClick={drift}>Check drift</button>}
      <button className={quiet ? undefined : 'primary'} title="Rollout page: the plan for Proxmox and the modules for the guests, then apply, configure or deploy"
        onClick={() => go(target ? `/rollout/${encodeURIComponent(target)}` : '/rollout')}>
        <Icon name="play" /> {canWrite ? <>Review &amp; roll out</> : 'Review rollout'}
      </button>
      {error && <span className="error inline" role="alert"><ErrorText error={error} /></span>}
    </div>
  )
}
