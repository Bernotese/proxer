import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import { Icon } from './icons'

/**
 * The way into a rollout. Plan, apply, configure and deploy all live on the rollout page, which shows
 * the stages (spec → Proxmox → guests → verify) each of them runs before anything starts.
 */
export default function RunButtons({ target }: { target?: string }) {
  const [error, setError] = useState<string | null>(null)
  const drift = async () => {
    setError(null)
    try { const job = await api.startJob('drift', null, { guests: true }); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="row gap">
      <button className="primary" title="See what would change on Proxmox and in the guests, then run it"
        onClick={() => go(target ? `/rollout/${encodeURIComponent(target)}` : '/rollout')}>
        <Icon name="play" /> Review &amp; roll out
      </button>
      {!target && <button title="Compare Proxmox and the guests with the spec (changes nothing)" onClick={drift}>Check drift</button>}
      {error && <span className="error inline">{error}</span>}
    </div>
  )
}
