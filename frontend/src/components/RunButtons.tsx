import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import type { JobAction } from '../types'

const ACTIONS: { action: JobAction; label: string; title: string; primary?: boolean; danger?: boolean }[] = [
  { action: 'plan', label: 'Plan', title: 'terraform plan: show what would change on Proxmox' },
  { action: 'deploy', label: 'Deploy', title: 'terraform apply, then ansible-playbook', primary: true },
  { action: 'configure', label: 'Configure only', title: 'ansible-playbook on existing machines' },
]

export default function RunButtons({ withDestroy = false }: { withDestroy?: boolean }) {
  const [error, setError] = useState<string | null>(null)
  const run = async (action: JobAction) => {
    if (action === 'destroy' && !confirm('Destroy ALL machines managed by Proxer on Proxmox?')) return
    try {
      const job = await api.startJob(action)
      go(`/jobs/${job.id}`)
    } catch (e) { setError((e as Error).message) }
  }
  const list = withDestroy ? [...ACTIONS, { action: 'destroy' as JobAction, label: 'Destroy all', title: 'terraform destroy', danger: true }] : ACTIONS
  return (
    <div className="row gap">
      {list.map((a) => (
        <button key={a.action} title={a.title} className={a.primary ? 'primary' : a.danger ? 'danger' : ''} onClick={() => run(a.action)}>
          {a.label}
        </button>
      ))}
      {error && <span className="error inline">{error}</span>}
    </div>
  )
}
