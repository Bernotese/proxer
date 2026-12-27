import { useEffect, useState } from 'react'
import { api } from '../api'
import { useRole } from '../me'
import { go } from '../router'
import type { HubCatalog, HubImage } from '../types'
import { plural } from '../hub'
import { Icon } from './icons'
import { ErrorBox, Led, Modal } from './ui'

/** Set once the setup step was done or put off, per browser: it is an offer, not a state of the workspace. */
export const SETUP_SEEN = 'proxer:setup-seen'
const BASE = 'base'
const seen = () => { try { return localStorage.getItem(SETUP_SEEN) === '1' } catch { return false } }
const remember = () => { try { localStorage.setItem(SETUP_SEEN, '1') } catch { /* private mode: asked again next time */ } }

/**
 * The first step in a new workspace: it has no modules and no images, so the first login offers the hub's set
 * "base" and one image. One button does both; each is one hub call and one commit.
 */
/** An image new machines can start from by default: not an appliance, which is one finished system with a purpose of its own. */
const startable = (i: HubImage) => i.compatible && !i.image.appliance

export default function Setup() {
  const { canWrite } = useRole()
  const [hub, setHub] = useState<HubCatalog | null>(null)
  const [image, setImage] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<{ modules: number; baseline: number; image: string; isDefault: boolean } | null>(null)

  useEffect(() => {
    if (!canWrite || seen()) return
    let stale = false
    Promise.all([api.modules(), api.images(), api.hub()]).then(([mods, imgs, h]) => {
      if (stale || mods.length > 0 || imgs.images.length > 0) return
      const usable = h.images.filter(startable)
      if (!h.sets.some((s) => s.id === BASE) && !usable.length) return
      // the suggestion: the newest Ubuntu, else the first image
      const ubuntu = usable.filter((i) => i.os === 'ubuntu').sort((a, b) => b.id.localeCompare(a.id, undefined, { numeric: true }))
      setImage((ubuntu[0] ?? usable[0])?.id ?? '')
      setHub(h)
    }).catch(() => { /* no hub, no offer: the pages show their own errors */ })
    return () => { stale = true }
  }, [canWrite])

  if (!hub) return null
  const base = hub.sets.find((s) => s.id === BASE)
  const images = hub.images.filter(startable)
  const names = new Map(hub.modules.map((m) => [m.id, m.name]))
  const close = () => { remember(); setHub(null) }
  const run = async () => {
    setBusy(true); setError(null)
    try {
      // two hub calls; when the second fails the first stays done and the dialog says so
      // a usable start: the set's modules go into the baseline, the image becomes the default when none is set
      const set = base ? await api.hubInstallSet(BASE, { baseline: true }) : { installed: [], baseline: [] }
      let isDefault = false
      if (image) {
        try { isDefault = (await api.hubAddImage(image, true)).default } catch (e) {
          throw new Error(`${base ? `The set is installed (${plural(set.installed.length, 'module')}), but the image was not added: ` : ''}${(e as Error).message}`, { cause: e })
        }
      }
      remember()
      setDone({ modules: set.installed.length, baseline: set.baseline?.length ?? 0, image, isDefault })
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  if (done) return (
    <Modal title="The workspace is set up" onClose={close} className="narrow">
      <p className="status-line ok-text setup-done"><Led tone="ok" />
        <span>{base && <>Installed {plural(done.modules, 'module')} from the hub{done.baseline > 0 ? <> and put {done.baseline === done.modules ? 'them' : `${done.baseline} of the set's`} into the baseline</> : <>; the baseline had the set's modules already</>}. </>}
        {done.image && <>Added the image {hub.images.find((i) => i.id === done.image)?.name ?? done.image}{done.isDefault ? ': it is the default image, so new machines start from it.' : '. The default image stays as it was.'}</>}</span></p>
      <ol className="setup-next">
        {done.image && <li><strong>Build the image</strong> once on the Images page: Proxer downloads it and turns it into a Proxmox template.</li>}
        {base && <li><strong>Look at the baseline</strong> under Modules: the set's modules are in it, so every machine gets them. Change it as you like.</li>}
        <li><strong>Create a machine</strong> under Machines.</li>
      </ol>
      <div className="row gap modal-foot">
        <span className="grow" />
        <button onClick={close}>Close</button>
        {base && <button onClick={() => { close(); go('/modules/~baseline') }}>Edit the baseline</button>}
        <button className="primary" onClick={() => { close(); go(done.image ? '/images' : '/modules') }}>{done.image ? 'Open Images' : 'Open Modules'}</button>
      </div>
    </Modal>
  )

  return (
    <Modal title="Set up this workspace" onClose={close} className="setup">
      <ErrorBox error={error} />
      <p>This workspace has no modules and no images yet. Both come from the <strong>hub</strong>, the public catalog Proxer installs from. Start with what every machine should have: its modules go into the baseline and the image becomes the default for new machines. Everything can be changed or removed later.</p>
      {base && (
        <section className="setup-part">
          <h3><Icon name="layers" size={15} /> Set: {base.name} <span className="muted small">{plural(base.modules.length, 'module')}</span></h3>
          <p className="muted small">{base.description}</p>
          <div className="chips small">{base.modules.map((id) => <span key={id} className="chip" title={id}>{names.get(id) ?? id}</span>)}</div>
        </section>
      )}
      {images.length > 0 && (
        <section className="setup-part">
          <h3><Icon name="image" size={15} /> Image <span className="muted small">the system new machines start from</span></h3>
          <div className="setup-images" role="radiogroup" aria-label="Image">
            {images.map((i) => (
              <label key={i.id} className={image === i.id ? 'setup-image active' : 'setup-image'}>
                <input type="radio" name="setup-image" checked={image === i.id} onChange={() => setImage(i.id)} />
                <span><strong>{i.name}</strong><span className="muted small"> {i.version}</span></span>
              </label>
            ))}
            <label className={image === '' ? 'setup-image active' : 'setup-image'}>
              <input type="radio" name="setup-image" checked={image === ''} onChange={() => setImage('')} />
              <span>No image now</span>
            </label>
          </div>
        </section>
      )}
      <p className="muted small">More modules, sets and images are under Modules → Hub and Images → From the hub.</p>
      <div className="row gap modal-foot">
        <span className="grow" />
        <button onClick={close} title="The hub stays available under Modules and Images">Not now</button>
        <button className="primary" disabled={busy || (!base && !image)} onClick={run}>
          {busy ? 'Setting up…' : base && image ? 'Install the set and add the image' : base ? 'Install the set' : 'Add the image'}</button>
      </div>
    </Modal>
  )
}
