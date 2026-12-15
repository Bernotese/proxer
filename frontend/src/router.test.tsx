import { act, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { go, hasUnsavedChanges, setFlash, setLeaveGuard, takeFlash, useDirtyGuard, useRoute } from './router'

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
