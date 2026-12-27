import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setLastSave } from '../saveState'
import { PendingCommitBar, SaveNote } from './SaveNote'

let root: Root
let box: HTMLElement
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  await act(async () => root.render(<><PendingCommitBar /><SaveNote /></>))
})
afterEach(async () => {
  await act(async () => root.unmount())
  box.remove()
  setLastSave(null)
  vi.unstubAllGlobals()
})
const save = (commit: string | null, pending: boolean) => act(async () => setLastSave({ commit, pending }))

it('shows nothing before the first save and after one that changed nothing', async () => {
  expect(box.textContent).toBe('')
  await save(null, false)
  expect(box.textContent).toBe('')
})

it('shows the commit as a link to the history after a committed save', async () => {
  await save('abc1234', false)
  expect(box.textContent).toBe('Commit abc1234')
  expect(box.querySelector('a')!.getAttribute('href')).toBe('#/history/abc1234')
})

it('says "saved locally, commit pending" without a commit, until a later save is committed', async () => {
  await save(null, true)
  expect(box.textContent).toContain('Saved locally, commit pending.')
  expect(box.textContent).not.toContain('Commit abc')
  expect(box.querySelector('.pending-commit a')!.getAttribute('href')).toBe('#/history')
  await save('abc1234', false)
  expect(box.querySelector('.pending-commit')).toBeNull()
  expect(box.textContent).toBe('Commit abc1234')
})
