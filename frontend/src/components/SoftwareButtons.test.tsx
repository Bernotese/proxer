import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import type { Job, Me } from '../types'
import { setOpenChanges } from '../openChanges'
import RunButtons from './RunButtons'
import SoftwareButtons from './SoftwareButtons'

const viewer: Me = { kind: 'user', name: 'guest', role: 'viewer', scope: 'read', admin: false }
const operator: Me = { kind: 'user', name: 'op', role: 'operator', scope: 'write', admin: false }

let root: Root
let box: HTMLDivElement
const render = (ui: React.ReactNode, me: Me = operator) => act(async () => { root.render(<MeContext.Provider value={me}>{ui}</MeContext.Provider>) })
const buttons = () => [...box.querySelectorAll('button')]
const button = (text: string) => buttons().find((b) => b.textContent!.trim() === text)!
const click = (b: HTMLElement) => act(async () => { b.click() })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/machines')
  box = document.createElement('div')
  root = createRoot(box)
  setOpenChanges(null)
})
afterEach(async () => { await act(async () => root.unmount()); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('SoftwareButtons', () => {
  it('names check and apply apart and starts the job that the label promises', async () => {
    const onRun = vi.fn()
    await render(<SoftwareButtons target="web01" onRun={onRun} />)
    expect(buttons().map((b) => b.textContent)).toEqual(['Check software', 'Roll out software'])

    await click(button('Check software'))
    expect(onRun).toHaveBeenLastCalledWith('check')
    await click(button('Roll out software'))
    expect(onRun).toHaveBeenLastCalledWith('configure')
  })

  it('says target and effect in the tooltip and the accessible name', async () => {
    await render(<SoftwareButtons target="web01" onRun={() => {}} />)
    expect(button('Check software').getAttribute('aria-label')).toBe('Check software on web01')
    expect(button('Check software').title).toBe('Check software on web01: report what the modules would change. Changes nothing.')
    expect(button('Roll out software').getAttribute('aria-label')).toBe('Roll out software on web01')
    expect(button('Roll out software').title).toBe('Roll out software on web01: run the modules and change what differs.')
  })

  it('is disabled with the reason while it cannot run', async () => {
    const onRun = vi.fn()
    await render(<SoftwareButtons target="nas" onRun={onRun} blocked="No modules selected yet" />)
    expect(buttons().every((b) => b.disabled && b.title === 'No modules selected yet')).toBe(true)
    await click(button('Roll out software'))
    expect(onRun).not.toHaveBeenCalled()
  })
})

describe('RunButtons', () => {
  it('opens the rollout of its machine, while there is something to roll out', async () => {
    await render(<RunButtons target="web 01" />)
    expect(button('Review rollout').getAttribute('aria-label')).toBe('Review rollout of web 01')
    await click(button('Review rollout'))
    expect(window.location.hash).toBe('#/rollout/web%2001')

    await act(async () => setOpenChanges({ count: 1, machines: [{ name: 'db', kind: 'new', type: 'vm', changes: [] }] }))
    expect(buttons()).toEqual([])
    await render(<RunButtons target="db" />)
    expect(buttons()).toHaveLength(1)
  })

  it('starts the drift check for every machine, read-only job "drift"', async () => {
    const start = vi.spyOn(api, 'startJob').mockResolvedValue({ id: 'd1' } as Job)
    await render(<RunButtons />)
    expect(button('Check drift').title).toContain('all machines')
    await click(button('Check drift'))
    expect(start).toHaveBeenCalledWith('drift', null, { guests: true })
    expect(window.location.hash).toBe('#/jobs/d1')
  })

  it('shows a viewer the preview only: no button that starts a run', async () => {
    const start = vi.spyOn(api, 'startJob')
    await render(<RunButtons />, viewer)
    expect(buttons()).toEqual([])
    await render(<RunButtons target="web01" />, viewer)
    expect(buttons().map((b) => b.textContent!.trim())).toEqual(['Review rollout'])
    expect(button('Review rollout').title).not.toContain('apply, configure or deploy')
    await click(button('Review rollout'))
    expect(start).not.toHaveBeenCalled()
  })

  it('has no fleet-wide drift check next to one machine', async () => {
    await render(<RunButtons target="web01" />)
    expect(buttons().map((b) => b.textContent!.trim())).toEqual(['Review rollout'])
  })
})
