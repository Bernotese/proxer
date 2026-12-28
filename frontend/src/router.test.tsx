import { act, Suspense, use, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { go, hasUnsavedChanges, replaceAddress, setFlash, setLeaveGuard, takeFlash, useDirtyGuard, useRoute, useRouting } from './router'

let root: Root
let route: string[]
let leave: () => void
const onRender = (r: string[], l: () => void) => { route = r; leave = l }
function Page({ dirty, report }: { dirty: boolean; report: typeof onRender }) {
  const current = useRoute()
  const done = useDirtyGuard(dirty, 'Leave?')
  useEffect(() => report(current, done))
  return null
}
const render = (dirty: boolean) => act(async () => root.render(<Page dirty={dirty} report={onRender} />))
/** Change the address and wait for the browser's (asynchronous) hashchange event. */
const visit = (hash: string) => act(async () => { go(hash); await new Promise((r) => setTimeout(r, 5)) })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  window.history.replaceState(null, '', '#/')
  root = createRoot(document.createElement('div'))
})
afterEach(async () => {
  await act(async () => root.unmount())
  setLeaveGuard(null)
})

describe('useRoute', () => {
  it('splits the hash and decodes every part on its own', async () => {
    await render(false)
    expect(route).toEqual([])
    await visit('/secrets/prod%2Fdb%20password/')
    expect(route).toEqual(['secrets', 'prod/db password'])
  })

  it('keeps a part that is not valid URL encoding instead of crashing', async () => {
    await render(false)
    await visit('/code/100%')
    expect(route).toEqual(['code', '100%'])
  })
})

describe('an address from before two pages became one', () => {
  it('becomes the new one, on arrival and later, and "back" does not end up in between', async () => {
    window.history.replaceState(null, '', '#/drift/web%2001')
    await render(false)
    expect([route, window.location.hash]).toEqual([['rollout', '~drift', 'web 01'], '#/rollout/~drift/web%2001'])
    await visit('/what-runs')
    expect([route, window.location.hash]).toEqual([['map', 'list'], '#/map/list'])
    await visit('/deletions')
    expect(route).toEqual(['rollout', '~deletions'])
  })
})

describe('a page whose file is still on its way', () => {
  it('takes no edits meanwhile, and is guarded again when the user comes back to it', async () => {
    let open!: () => void
    const gate = new Promise<void>((r) => { open = r })
    let ready = false
    let leaving = false
    const Slow = () => { if (!ready) use(gate); return null }
    const Shell = () => {
      const r = useRouting()
      useEffect(() => { leaving = r.leaving; route = r.route })
      return <Suspense>{r.route[0] === 'slow' ? <Slow /> : <Editor />}</Suspense>
    }
    const Editor = () => { useDirtyGuard(true, 'Leave?'); return null }
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    await act(async () => root.render(<Shell />))
    await visit('/slow')
    expect(confirm).toHaveBeenCalledTimes(1)
    await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
    expect(leaving).toBe(true)
    expect(route).toEqual([])  // still the editor

    await visit('/')
    expect(leaving).toBe(false)
    expect(hasUnsavedChanges()).toBe(true)

    await visit('/slow')
    expect(confirm).toHaveBeenCalledTimes(2)
    ready = true
    await act(async () => { open(); await gate })
    expect(route).toEqual(['slow'])
    expect(leaving).toBe(false)
    expect(hasUnsavedChanges()).toBe(false)
  })
})

describe('unsaved changes', () => {
  it('stays on the page, with its address, when the user declines', async () => {
    await render(false)
    await visit('/vms/web01')
    await render(true)
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    await visit('/jobs')
    expect(confirm).toHaveBeenCalledExactlyOnceWith('Leave?')
    expect(route).toEqual(['vms', 'web01'])
    expect(window.location.hash).toBe('#/vms/web01')
    expect(hasUnsavedChanges()).toBe(true)
  })

  it('puts back the address a page gave itself, not the one it was opened with', async () => {
    await render(false)
    await visit('/vms/web01/add-module/nginx')
    replaceAddress('/vms/web01')
    await render(true)
    vi.stubGlobal('confirm', vi.fn(() => false))
    await visit('/jobs')
    expect(window.location.hash).toBe('#/vms/web01')
  })

  it('leaves when the user agrees', async () => {
    await render(true)
    vi.stubGlobal('confirm', () => true)
    await visit('/jobs')
    expect(route).toEqual(['jobs'])
    expect(hasUnsavedChanges()).toBe(false)
  })

  it('does not ask after leave() (a saved form), nor once the form is clean', async () => {
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    await render(true)
    leave()
    await visit('/jobs')
    await render(true)
    await render(false)
    await visit('/vms')
    expect(route).toEqual(['vms'])
    expect(confirm).not.toHaveBeenCalled()
  })
})

it('hands a flash message over once', () => {
  setFlash('removed')
  expect(takeFlash()).toBe('removed')
  expect(takeFlash()).toBeNull()
})
