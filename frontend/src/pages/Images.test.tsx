import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ImageOut } from '../types'
import Images from './Images'

const image = (id: string, name: string): ImageOut => ({
  id, name, url: `https://example.org/${id}.img`, os: 'ubuntu', packages: [], upgrade: true, versions: [],
}) as ImageOut

const data = vi.hoisted(() => ({ images: [] as unknown[], vms: [] as unknown[] }))
vi.mock('../api', () => ({
  api: {
    images: () => Promise.resolve({ images: data.images, error: null }),
    vms: () => Promise.resolve(data.vms),
    hub: () => Promise.resolve({ sources: [], modules: [], images: [], sets: [], updates: 0 }),
  },
}))

let root: Root
let host: HTMLElement
const show = (focus?: string) => act(async () => root.render(<Images focus={focus} />))
const marked = () => Array.from(document.querySelectorAll('.img-target')).map((c) => c.id)

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  data.vms = []
  data.images = [image('ubuntu-24', 'Ubuntu'), image('ubuntu-24-custom', 'Ubuntu'), image('debian-13', 'Debian 13')]
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

describe('Images: the image from the address', () => {
  it('marks and focuses the card of that ID, not another image of the same name', async () => {
    await show('ubuntu-24-custom')
    expect(marked()).toEqual(['image-ubuntu-24-custom'])
    expect(document.activeElement?.id).toBe('image-ubuntu-24-custom')
    expect(document.querySelectorAll('.img-card').length).toBe(3)
  })

  it('opens the same image again after a reload', async () => {
    await show('ubuntu-24')
    await act(async () => root.unmount())
    root = createRoot(host)
    await show('ubuntu-24')
    expect(marked()).toEqual(['image-ubuntu-24'])
    expect(document.activeElement?.id).toBe('image-ubuntu-24')
  })

  it('follows the address to another image', async () => {
    await show('ubuntu-24')
    await show('debian-13')
    expect(marked()).toEqual(['image-debian-13'])
    expect(document.activeElement?.id).toBe('image-debian-13')
  })

  it('says that an image is gone and still shows the others', async () => {
    await show('removed-image')
    const note = document.querySelector('[role="status"]')
    expect(note?.textContent).toContain('There is no image removed-image')
    expect(note?.querySelector('a')?.getAttribute('href')).toBe('#/images')
    expect(marked()).toEqual([])
    expect(document.querySelectorAll('.img-card').length).toBe(3)
  })

  it('marks nothing and says nothing on the plain overview', async () => {
    await show()
    expect(marked()).toEqual([])
    expect(document.querySelector('[role="status"]')).toBeNull()
  })
})

it('links the machines an image is for, a long list behind its number, and has the rare actions in the menu', async () => {
  const made = (name: string, of: string) => ({ vm: { name, image: of } })
  data.vms = [made('db01', 'debian-13'), ...[1, 2, 3, 4, 5].map((i) => made(`web0${i}`, 'ubuntu-24'))]
  await show()
  const card = (id: string) => document.getElementById(`image-${id}`)!
  expect(card('debian-13').querySelector('a[href="#/vms/db01"]')).not.toBeNull()
  expect(card('ubuntu-24').querySelector('.img-used summary')!.textContent).toBe('5 machines')
  expect(card('ubuntu-24').querySelectorAll('.img-used a')).toHaveLength(5)
  const texts = () => [...card('debian-13').querySelectorAll('button')].map((b) => b.textContent)
  expect(texts().some((t) => t!.includes('Remove'))).toBe(false)
  await act(async () => card('debian-13').querySelector<HTMLButtonElement>('button[aria-haspopup]')!.click())
  expect([...document.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent!.slice(0, 7))).toEqual(['Duplica', 'Remove…'])
})
