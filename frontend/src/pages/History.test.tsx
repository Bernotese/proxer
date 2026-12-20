import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Commit, PendingCommit } from '../types'
import History from './History'

const data = vi.hoisted(() => ({ commits: [] as unknown[], pending: [] as unknown[] }))
vi.mock('../api', () => ({ api: { history: async () => data.commits, historyPending: async () => data.pending } }))

let root: Root
let box: HTMLElement
const render = async (commits: Commit[], pending: PendingCommit[]) => {
  Object.assign(data, { commits, pending })
  await act(async () => root.render(<History />))
  await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}
const COMMIT: Commit = { hash: 'abc1234', author: 'user-admin', date: '2026-12-20T10:00:00+00:00', subject: 'proxer: add vm db01' }

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
})
afterEach(async () => {
  await act(async () => root.unmount())
  box.remove()
  vi.unstubAllGlobals()
})

it('lists the commits and no notice when nothing is pending', async () => {
  await render([COMMIT], [])
  expect(box.querySelector('.commit-log')!.textContent).toContain('proxer: add vm db01')
  expect(box.querySelector('.pending-commit')).toBeNull()
})

it('names what is saved but not committed yet, apart from the commits', async () => {
  await render([COMMIT], [{ message: 'proxer: add vm web01', author: 'user-anna', paths: ['vms/web01.yaml'] }])
  const notice = box.querySelector('.pending-commit')!
  expect(notice.textContent).toContain('Saved locally, commit pending.')
  expect(notice.textContent).toContain('proxer: add vm web01')
  expect(notice.textContent).toContain('user-anna: vms/web01.yaml')
  expect(box.querySelector('.commit-log')!.textContent).not.toContain('web01')
})
