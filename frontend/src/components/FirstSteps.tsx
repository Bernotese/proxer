import { useEffect, useState } from 'react'
import { api } from '../api'
import { seen } from '../answers'
import { useRole } from '../me'
import { go } from '../router'
import type { ImageOut } from '../types'
import { Icon } from './icons'

const built = (images: ImageOut[] | undefined) => (images ? images.some((i) => i.versions.length > 0) : null)

/**
 * The buttons of an instance without machines. A machine needs a built image, so while there is none the way to
 * the images is the main button; with one, creating the machine is.
 */
export default function FirstSteps({ hardware = false }: { hardware?: boolean }) {
  const { canWrite } = useRole()
  const [image, setImage] = useState(() => built(seen<{ images: ImageOut[] }>('/api/images')?.images))
  useEffect(() => { api.images().then((r) => setImage(built(r.images))).catch(() => {}) }, [])
  const first = image === false
  const create = canWrite && <button key="create" className={first ? undefined : 'primary'} title={first ? 'It needs a built image to pick' : undefined} onClick={() => go('/vms/new')}><Icon name="plus" />Create a machine</button>
  const images = <button key="images" className={first ? 'primary' : undefined} onClick={() => go('/images')}>{first ? 'Build an image first' : 'Go to images'}</button>
  return (
    <div className="row gap wrap">
      {first ? [images, create] : [create, images]}
      {hardware && canWrite && <button onClick={() => go('/hosts/new')}>Add hardware</button>}
    </div>
  )
}
