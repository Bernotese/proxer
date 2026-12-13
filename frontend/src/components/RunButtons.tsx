import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import type { JobAction, Plan } from '../types'
import PlanTable from './PlanTable'
import { Card, ErrorBox } from './ui'

/** Plan / Apply / Deploy / Check drift. Apply and Deploy show the plan first and ask before destroying. */
export default function RunButtons({ target }: { target?: string }) {
  const [error, setError] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<{ action: JobAction; plan: Plan } | null>(null)
  const [allowDestroy, setAllowDestroy] = useState(false)
  const [allowReplace, setAllowReplace] = useState(false)
  const [busy, setBusy] = useState(false)

  const start = async (action: JobAction, options: Record<string, unknown> = {}) => {
    setError(null)
    try {
      const job = await api.startJob(action, target ?? null, options)
      go(`/jobs/${job.id}`)
    } catch (e) { setError((e as Error).message) }
  }
  const review = async (action: JobAction) => {
    setBusy(true); setError(null)
    try {
      const plan = await api.plan()
      setAllowDestroy(false); setAllowReplace(false)
      setConfirming({ action, plan: target ? { ...plan, changes: plan.changes.filter((c) => c.vm === target) } : plan })
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  const changes = confirming?.plan.changes ?? []
  const hasDestroy = changes.some((c) => c.kind === 'destroy')
  const hasReplace = changes.some((c) => c.kind === 'replace')
  return (
    <>
      <div className="row gap">
        <button title="Read-only: what would change on Proxmox" onClick={() => start('plan')}>Plan</button>
        <button disabled={busy} title="Create and change VMs on Proxmox" onClick={() => review('apply')}>Apply</button>
        <button disabled={busy} className="primary" title="Apply, then run the modules on the guests" onClick={() => review('deploy')}>Deploy</button>
        {!target && <button title="Compare Proxmox and guests with the spec" onClick={() => start('drift', { guests: true })}>Check drift</button>}
        {error && <span className="error inline">{error}</span>}
      </div>
      {confirming && (
        <div className="modal-backdrop" onClick={() => setConfirming(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <Card title={`${confirming.action === 'deploy' ? 'Deploy' : 'Apply'}${target ? ` ${target}` : ''}: review the plan`}>
              <ErrorBox error={error} />
              <PlanTable changes={changes} empty={confirming.action === 'deploy' ? 'No VM changes. The modules still run on the guests.' : 'Nothing to change.'} />
              {hasDestroy && <label className="check"><input type="checkbox" checked={allowDestroy} onChange={(e) => setAllowDestroy(e.target.checked)} /> Allow destroying VMs that are no longer in the spec</label>}
              {hasReplace && <label className="check"><input type="checkbox" checked={allowReplace} onChange={(e) => setAllowReplace(e.target.checked)} /> Allow recreating VMs (their disks are lost)</label>}
              <div className="row gap" style={{ marginTop: 12, justifyContent: 'flex-end' }}>
                <button onClick={() => setConfirming(null)}>Cancel</button>
                <button className="primary"
                  onClick={() => { const a = confirming.action; setConfirming(null); start(a, { allow_destroy: allowDestroy, allow_replace: allowReplace, destroy_vmids: changes.filter((c) => c.kind === 'destroy' && c.vmid).map((c) => c.vmid) }) }}>
                  {confirming.action === 'deploy' ? 'Deploy' : 'Apply'}
                </button>
              </div>
            </Card>
          </div>
        </div>
      )}
    </>
  )
}
