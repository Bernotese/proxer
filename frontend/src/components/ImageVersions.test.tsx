import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { ImageUpdate, JobFull, UpdateContainer } from '../types'
import { ImageVersionDialog } from './ImageVersions'

const container = { name: 'web', image: 'a/web:v1.0', newer: [{ tag: 'v1.1', major: false }, { tag: 'v2.0', major: true }] } as UpdateContainer
const plan = (over: Partial<ImageUpdate> = {}): ImageUpdate => ({
  saved: false, backup: false, back_up: ['web01'], run: { action: 'configure', target: 'web01' },
  place: { kind: 'machine', id: 'web01', module: 'compose-app', also: [], changes: [{ image: 'a/web', from: 'v1.0', to: 'v1.1' }] }, ...over,
})
const run = (id: string, status = 'succeeded') => ({ id, status }) as JobFull
let box: HTMLElement, root: Root, order: string[]
const text = () => document.querySelector('[role="dialog"]')!.textContent!
const button = (t: string) => [...document.querySelectorAll('button')].find((b) => b.textContent!.startsWith(t))!
const show = async (host = false) => { await act(async () => root.render(<ImageVersionDialog machine="web01" host={host} container={container} onClose={() => {}} />)) }
const press = async (t: string) => { await act(async () => button(t).click()); await act(async () => { await vi.advanceTimersByTimeAsync(5000) }) }

beforeEach(() => {
  vi.useFakeTimers()
  order = []
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
  window.location.hash = ''
  vi.spyOn(api, 'previewImageUpdate').mockResolvedValue(plan())
  vi.spyOn(api, 'saveImageUpdate').mockImplementation(async (_m, _c, tag) => { order.push(`save ${tag}`); return plan({ saved: true }) })
  vi.spyOn(api, 'startJob').mockImplementation(async (action, target, options) => { order.push(`${action} ${target} ${JSON.stringify(options ?? {})}`); return run(action) })
  vi.spyOn(api, 'job').mockImplementation(async (id) => run(id))
})
afterEach(() => { act(() => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.useRealTimers() })

describe('taking over a newer image version', () => {
  it('backs up, then saves, then starts the run', async () => {
    await show()
    expect(text()).toContain('v1.0 → v1.1')
    await press('Update to v1.1')
    expect(order).toEqual(['vm-backup web01 {}', 'save v1.1', 'configure web01 {}'])
    expect(window.location.hash).toBe('#/jobs/configure')
  })

  it('saves nothing when the backup fails', async () => {
    vi.spyOn(api, 'job').mockResolvedValue(run('vm-backup', 'failed'))
    await show()
    await press('Update to v1.1')
    expect(order).toEqual(['vm-backup web01 {}'])
    expect(document.querySelector('[role="alert"]')!.textContent).toContain('failed')
  })

  it('leaves the backup of an app to its own run', async () => {
    const app = plan({ backup: true, run: { action: 'app-install', target: 'pics' }, place: { ...plan().place, kind: 'app', id: 'pics' } })
    vi.spyOn(api, 'previewImageUpdate').mockResolvedValue(app)
    vi.spyOn(api, 'saveImageUpdate').mockResolvedValue(app)
    await show()
    await press('Update to v1.1')
    expect(order).toEqual(['app-install pics {}'])
  })

  it('says why a version cannot be taken over, and warns about a major one', async () => {
    vi.spyOn(api, 'previewImageUpdate').mockImplementation(async (_m, _c, tag) => { if (tag === 'v1.1') throw new Error('Change it on the Baseline page.'); return plan() })
    await show()
    expect(text()).toContain('Change it on the Baseline page.')
    expect(button('Update to').disabled).toBe(true)
    await act(async () => document.querySelectorAll<HTMLInputElement>('input[type="radio"]')[1].click())
    expect(text()).toContain('A new major version can need changes')
    expect(button('Update to v2.0').disabled).toBe(false)
  })

  it('backs up every machine of a job, and starts a run that is left over without saving again', async () => {
    const job = plan({ back_up: ['web01', 'web02'], run: { job: 'pics' }, place: { ...plan().place, kind: 'job', id: 'pics', also: ['web02'] } })
    vi.spyOn(api, 'previewImageUpdate').mockResolvedValue(job)
    vi.spyOn(api, 'saveImageUpdate').mockImplementation(async (_m, _c, tag, place) => { order.push(`save ${tag} ${place.id}`); return job })
    vi.spyOn(api, 'runJobDef').mockRejectedValueOnce(new Error('another job is still running')).mockImplementation(async (id) => { order.push(`run ${id}`); return run('r1') })
    await show()
    await press('Update to v1.1')
    expect(order).toEqual(['vm-backup web01 {}', 'vm-backup web02 {}', 'save v1.1 pics'])
    expect(text()).toContain('Only its run is missing')
    await press('Start the run again')
    expect(order.slice(3)).toEqual(['run pics'])
  })

  it('offers no backup for a physical host', async () => {
    vi.spyOn(api, 'previewImageUpdate').mockResolvedValue(plan({ back_up: [] }))
    await show(true)
    expect(document.querySelector('input[type="checkbox"]')).toBeNull()
    await press('Update to v1.1')
    expect(order[0]).toBe('save v1.1')
  })
})
