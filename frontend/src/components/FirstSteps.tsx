import { useEffect, useState } from 'react'
import { api } from '../api'
import { seen } from '../answers'
import { useRole } from '../me'
import { go } from '../router'
import type { ImageOut } from '../types'
import { Icon } from './icons'
import { Led } from './ui'

const built = (images: ImageOut[] | undefined) => (images ? images.some((i) => i.versions.length > 0) : null)
const any = (images: ImageOut[] | undefined) => (images ? images.length > 0 : null)

/**
 * The buttons of an instance without machines. A machine needs a built image, so while there is none the way to
 * the images is the main button; with one, creating the machine is. `steps`: above them the way as a list that is
 * ticked off, so the thread of the setup dialog is not lost with it.
 */
export default function FirstSteps({ hardware = false, steps = false }: { hardware?: boolean; steps?: boolean }) {
  const { canWrite } = useRole()
  const [image, setImage] = useState(() => built(seen<{ images: ImageOut[] }>('/api/images')?.images))
  const [added, setAdded] = useState(() => any(seen<{ images: ImageOut[] }>('/api/images')?.images))
  useEffect(() => { api.images().then((r) => { setImage(built(r.images)); setAdded(any(r.images)) }).catch(() => {}) }, [])
  const first = image === false
  const create = canWrite && <button key="create" className={first ? undefined : 'primary'} title={first ? 'It needs a built image to pick' : undefined} onClick={() => go('/vms/new')}><Icon name="plus" />Create a machine</button>
  const images = <button key="images" className={first ? 'primary' : undefined} onClick={() => go('/images')}>{first ? 'Build an image first' : 'Go to images'}</button>
  const list: [boolean | null, string, string, string][] = [
    [added, 'Add an OS image', 'from the hub, on the page Images', '#/images'],
    [image, 'Build it once', 'Proxer downloads it and turns it into a template on Proxmox', '#/images'],
    [false, 'Create the first machine', 'size it, pick the image and the modules to install', '#/vms/new'],
  ]
  const next = list.findIndex(([done]) => !done)
  return (
    <>
    {steps && (
      <ol className="first-steps" aria-label="First steps">
        {list.map(([done, title, text, href], i) => (
          <li key={title} className={done ? 'done' : i === next ? 'next' : undefined}>
            <Led tone={done ? 'ok' : i === next ? 'off' : 'none'} label={done ? 'done' : i === next ? 'next' : 'later'} />
            <span>{i === next ? <a href={href}><strong>{title}</strong></a> : <strong>{title}</strong>} <span className="muted small">{text}</span></span>
          </li>
        ))}
        <li className="muted small first-steps-also">Every machine gets the modules of the <a href="#/modules/~baseline">baseline</a>. Look at it once before the first rollout.</li>
      </ol>
    )}
    <div className="row gap wrap">
      {first ? [images, create] : [create, images]}
      {hardware && canWrite && <button onClick={() => go('/hosts/new')}>Add hardware</button>}
    </div>
    </>
  )
}
