// @vitest-environment happy-dom
import { act, type ReactElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ImageVersionDialog } from '../components/ImageVersions'
import GoodToKnow from '../components/GoodToKnow'
import { forget } from '../answers'
import type { Feature, Need, UpdateContainer } from '../types'
import Requirements from './Requirements'

const api = vi.hoisted(() => ({ needs: vi.fn(), previewImageUpdate: vi.fn() }))
vi.mock('../api', () => ({ api }))
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })

const need = (text: string, state: Need['state'], more: Partial<Need> = {}): Need => ({ text, state, required: true, detail: '', href: '#/backups', action: 'Set up backups', ...more })
const feature = (id: string, state: Feature['state'], needs: Need[]): Feature => ({
  id, title: `Title of ${id}`, area: 'Apps', text: 'Does something.', href: '#/apps', state, used: true, needs, without: 'It stops.', notes: ['Read this first.'], doc: 'https://docs.example/guide#x',
})
const place = need('A backup server', 'missing', { detail: 'the storage pbs is not in Proxmox yet' })
let root: Root, box: HTMLElement
const show = (el: ReactElement) => act(async () => root.render(el))
const button = (text: string) => [...box.ownerDocument.querySelectorAll('button')].find((b) => b.textContent === text)!

beforeEach(() => { window.location.hash = ''; api.needs.mockReset(); box = document.body.appendChild(document.createElement('div')); root = createRoot(box) })
afterEach(() => { act(() => root.unmount()); document.body.innerHTML = '' })

it('groups the functions by what they lack, and asks again', async () => {
  api.needs.mockResolvedValue({ features: [feature('ok', 'ready', [need('A', 'ok')]), feature('app_updates', 'missing', [place]), feature('dns', 'unused', [need('B', 'missing')])] })
  await show(<Requirements />)
  expect([...box.querySelectorAll('.card h2')].map((h) => h.textContent)).toEqual(['Something is missing', 'Not set up', 'Ready'])
  expect([...box.querySelectorAll<HTMLDetailsElement>('.need-row')].map((d) => d.open)).toEqual([true, false, false])
  expect(box.querySelector('.need-go')!.getAttribute('href')).toBe('#/backups')
  api.needs.mockResolvedValue({ features: [feature('app_updates', 'ready', [need('A', 'ok')])] })
  await act(async () => button('Check again').click())
  expect(api.needs).toHaveBeenLastCalledWith(true)
  expect(box.querySelectorAll('.card')).toHaveLength(1)
})

it('says on a page what is missing, only where asked to and without a link to the page itself', async () => {
  api.needs.mockResolvedValue({ features: [feature('app_updates', 'missing', [place, need('A channel', 'missing', { required: false })])] })
  await show(<GoodToKnow ids={['app_updates']} />)
  expect(box.querySelector('.needs-module')).toBeNull()
  expect(box.querySelector('summary')!.textContent).toBe('Good to know, 2 things not set up')
  await show(<GoodToKnow ids={['app_updates']} warn />)
  expect(box.querySelector('.needs-module')!.textContent).toContain('A backup server (the storage pbs is not in Proxmox yet). It stops.')
  window.location.hash = '#/backups'
  await show(<GoodToKnow key="again" ids={['app_updates']} />)
  expect(box.querySelector('.need-go')).toBeNull()
})

it('asks again after a write', async () => {
  api.needs.mockResolvedValue({ features: [feature('dns', 'unused', [need('B', 'missing')])] })
  await show(<GoodToKnow ids={['dns']} />)
  api.needs.mockResolvedValue({ features: [feature('dns', 'ready', [need('B', 'ok')])] })
  await act(async () => forget())
  expect(box.querySelector('summary')!.textContent).toBe('Good to know')
})

it('shows nothing for a function the account does not get, or when it cannot be read', async () => {
  api.needs.mockResolvedValue({ features: [] })
  await show(<GoodToKnow ids={['dns']} />)
  expect(box.innerHTML).toBe('')
  api.needs.mockRejectedValue(new Error('offline'))
  await show(<GoodToKnow key="again" ids={['dns']} />)
  expect(box.innerHTML).toBe('')
})

it('does not start an update whose backup cannot work, until the tick is gone', async () => {
  api.needs.mockResolvedValue({ features: [feature('image_updates', 'missing', [place])] })
  api.previewImageUpdate.mockResolvedValue({ place: { kind: 'machine', id: 'web01', module: 'compose-app', changes: [], also: [] }, back_up: ['web01'], run: { action: 'configure', target: 'web01' } })
  await show(<ImageVersionDialog machine="web01" host={false} container={{ name: 'app', newer: [{ tag: 'v2', major: false }] } as unknown as UpdateContainer} onClose={() => {}} />)
  expect(button('Update to v2').disabled).toBe(true)
  expect(document.querySelector('[role=alert]')!.textContent).toContain('Backups are not ready')
  await act(async () => document.querySelector<HTMLInputElement>('input[type=checkbox]')!.click())
  expect(button('Update to v2').disabled).toBe(false)
  expect(document.querySelector('[role=alert]')).toBeNull()
})
