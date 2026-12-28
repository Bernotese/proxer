import { useEffect, useState } from 'react'
import { api } from '../api'
import { jobEnd } from '../followJob'
import { blocker, useNeeds } from '../needs'
import { go } from '../router'
import type { ImageUpdate, UpdateContainer } from '../types'
import { NoBackupPlace } from './GoodToKnow'
import { ErrorBox, Modal } from './ui'

const PLACE = { app: 'the app', machine: 'the machine', job: 'the job' } as const
const placeHref = (p: ImageUpdate['place'], host: boolean) => `#/${{ app: 'apps', machine: host ? 'hosts' : 'vms', job: 'jobs/def' }[p.kind]}/${encodeURIComponent(p.id)}`

/** Take over a newer version of a container's image: which one, what changes where, a backup, and the run. */
export function ImageVersionDialog({ machine, host, container, onClose }: { machine: string; host: boolean; container: UpdateContainer; onClose: () => void }) {
  const versions = container.newer ?? []
  const [tag, setTag] = useState(versions[0]?.tag ?? '')
  const [plan, setPlan] = useState<ImageUpdate | null>(null)
  const [no, setNo] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [backup, setBackup] = useState(!host)
  const [busy, setBusy] = useState('')
  const [saved, setSaved] = useState<ImageUpdate['run'] | null>(null)  // the run can be started again without saving twice
  const backs = plan?.back_up.join(', ') || machine
  const { features } = useNeeds()
  const app = plan?.place.kind === 'app'
  const done = !!saved && !app  // its backup was made before it was saved; an app-install makes it in its run
  const gap = backup && !done && plan?.back_up.length ? blocker(features?.find((f) => f.id === 'image_updates')) : undefined
  const major = versions.find((v) => v.tag === tag)?.major

  useEffect(() => {
    let left = false
    setPlan(null); setNo(null)
    api.previewImageUpdate(machine, container.name, tag).then((p) => { if (!left) setPlan(p) }).catch((e) => { if (!left) setNo((e as Error).message) })
    return () => { left = true }
  }, [machine, container.name, tag])

  const start = async () => {
    if (!plan) return
    let run = saved
    setError(null)
    try {
      // an app-install backs up by itself; for the others the backup comes before anything is saved
      if (!run) {
        for (const name of backup && !app ? plan.back_up : []) { setBusy(`Backing up ${name}…`); await jobEnd((await api.startJob('vm-backup', name)).id) }
        setBusy('Saving…')
        run = (await api.saveImageUpdate(machine, container.name, tag, plan.place)).run
        setSaved(run)
      }
      setBusy('Starting…')
      const j = 'job' in run ? await api.runJobDef(run.job) : await api.startJob(run.action, run.target, app && !backup ? { backup: false } : {})
      go(`/jobs/${j.id}`)
    } catch (e) { setError((e as Error).message); setBusy('') }
  }

  return (
    <Modal className="upd-modal" title={`Newer version of ${container.name}`} onClose={() => { if (!busy) onClose() }}>
      <ErrorBox error={error} />
      <div className="stack">
        <fieldset className="plain-set" disabled={!!busy || !!saved}>
          <legend className="field-label">Version</legend>
          {versions.map((v) => (
            <label key={v.tag} className="check">
              <input type="radio" name="image-version" checked={tag === v.tag} onChange={() => setTag(v.tag)} />
              <span><code>{v.tag}</code> <span className="muted small">{v.major ? 'a new major version' : 'same major version'}</span></span>
            </label>
          ))}
        </fieldset>
        {no && <p className="warn-text small" role="status">{no}</p>}
        {!no && !plan && <p className="muted small" role="status">Looking where the version is set…</p>}
        {plan && <>
          <div>
            <div className="field-label">What changes</div>
            <p className="small">In {PLACE[plan.place.kind]} <a href={placeHref(plan.place, host)}>{plan.place.id}</a>, module <code>{plan.place.module}</code>:</p>
            <ul className="upd-changes small">{plan.place.changes.map((c) => <li key={c.image}><code>{c.image}</code> <span className="nowrap">{c.from} → <strong>{c.to}</strong></span></li>)}</ul>
          </div>
          {plan.place.also.length > 0 && <p className="warn-text small">The job sets this up on {plan.place.also.join(', ')} as well: the version changes there too.</p>}
          <p className={major ? 'warn-text small' : 'muted small'}>{major
            ? 'A new major version can need changes you have to make by hand. Read its release notes first.'
            : 'Read the release notes first: some versions need more than a new image.'}
            {plan.place.kind === 'app' && ' The app was made for the version it names. When a new version of the app catches up, that one counts again.'}</p>
          {!plan.back_up.length ? <p className="muted small">A physical host cannot be backed up by Proxmox: back it up yourself first.</p>
            : <label className="check"><input type="checkbox" checked={backup} disabled={!!busy || done} onChange={(e) => setBackup(e.target.checked)} />
                <span>Back up {backs} first <span className="muted small">{backup ? '(when the backup fails, nothing is updated)' : '(without one there is no way back when the new version changes the data)'}</span></span></label>}
          {gap && <NoBackupPlace need={gap} />}
        </>}
      </div>
      {saved && !busy && <p className="small" role="status">The version is saved in the workspace. Only its run is missing.</p>}
      {busy && <p className="muted small" role="status">{busy} Keep this window open.</p>}
      <div className="row gap modal-foot"><span className="grow" /><button onClick={onClose} disabled={!!busy}>Cancel</button>
        <button className="primary" disabled={!plan || !!busy || !!gap} onClick={start}>{saved ? 'Start the run again' : `Update to ${tag}`}</button></div>
    </Modal>
  )
}
