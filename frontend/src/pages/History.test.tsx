import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Commit, CommitDetail, PendingCommit } from '../types'
import History from './History'

const data = vi.hoisted(() => ({ commits: [] as unknown[], pending: [] as unknown[], details: {} as Record<string, unknown>, asked: [] as string[], paths: [] as string[], files: undefined as string[] | undefined }))
vi.mock('../api', () => ({
  api: {
    history: async (path?: string) => { data.paths.push(path ?? ''); return data.commits }, historyPending: async () => data.pending,
    files: async () => data.files ?? ['vms/db01.yaml'],
    commit: async (hash: string) => { data.asked.push(hash); if (!data.details[hash]) throw new Error('no such commit in the workspace'); return data.details[hash] },
  },
}))

let root: Root
let box: HTMLElement
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const render = async (commits: Commit[], pending: PendingCommit[], open?: string) => {
  Object.assign(data, { commits, pending })
  await act(async () => root.render(<History open={open} />))
  await flush()
}
const hashButton = (hash: string) => [...box.querySelectorAll<HTMLButtonElement>('button.commit-hash')].find((b) => b.textContent === hash)!
const click = async (b: HTMLElement) => { await act(async () => { b.click() }); await flush() }
const COMMIT: Commit = { hash: 'abc1234', author: 'user-admin', date: '2026-12-20T10:00:00+00:00', subject: 'proxer: add vm db01' }

beforeEach(() => {
  Object.assign(data, { details: {}, asked: [], paths: [] })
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

const FULL = 'abc1234' + '0'.repeat(33)
const DETAIL: CommitDetail = {
  ...COMMIT, id: FULL, hidden: 1,
  runs: [{ id: 'r1', action: 'deploy', target: 'db01', job_def: null, status: 'failed', created: 1 }],
  files: [
    { path: 'vms/db01.yaml', status: 'modified', binary: false, added: 1, deleted: 1, truncated: false, diff: '@@ -3,3 +3,3 @@\n name: db01\n-cores: 2\n+cores: 4\n password: ***' },
    { path: 'vms/old.yaml', status: 'deleted', binary: false, added: 0, deleted: 9, truncated: true, diff: '@@ -1,9 +0,0 @@\n-name: old' },
    { path: 'modules/demo/files/blob.bin', status: 'added', binary: true, added: 0, deleted: 0, truncated: false, diff: null },
    { path: 'modules/demo/files/late.txt', status: 'added', binary: false, added: 5, deleted: 0, truncated: true, diff: null },
  ],
}

it('asks for the files of a commit only when it is opened, and closes it again', async () => {
  data.details.abc1234 = DETAIL
  await render([COMMIT], [])
  expect(data.asked).toEqual([])
  expect(hashButton('abc1234').getAttribute('aria-expanded')).toBe('false')
  await click(hashButton('abc1234'))
  expect(data.asked).toEqual(['abc1234'])
  expect(hashButton('abc1234').getAttribute('aria-expanded')).toBe('true')
  const files = [...box.querySelectorAll('.commit-file')]
  expect(files.map((f) => f.querySelector('summary code')!.textContent)).toEqual(DETAIL.files.map((f) => f.path))
  expect(files.map((f) => f.querySelector('.badge')!.textContent)).toEqual(['modified', 'deleted', 'added', 'added'])
  // the diff as the server sent it (already masked), one line each, marked by kind
  const lines = [...files[0].querySelectorAll('.diff span')]
  expect(lines.map((l) => [l.className, l.textContent])).toEqual([
    ['hunk', '@@ -3,3 +3,3 @@'], ['', ' name: db01'], ['del', '-cores: 2'], ['add', '+cores: 4'], ['', ' password: ***'],
  ])
  expect(files[1].textContent).toContain('only the first part is shown')
  expect(files[2].querySelector('.diff')).toBeNull()
  expect(files[2].textContent).toContain('A binary file')
  expect(files[3].textContent).toContain('too large to show every file')
  expect(box.textContent).toContain('1 more file is on a protected path and not shown.')
  // the run that used this state, and no way to put anything back
  expect(box.querySelector('.commit-detail a[href="#/jobs/r1"]')!.textContent).toBe('deploy db01')
  expect(box.querySelectorAll('.commit-detail button')).toHaveLength(0)
  await click(hashButton('abc1234'))
  expect(box.querySelector('.commit-detail')).toBeNull()
})

it('opens the commit a run links to, by its full hash', async () => {
  data.details.abc1234 = DETAIL
  await render([COMMIT], [], FULL)
  expect(hashButton('abc1234').getAttribute('aria-expanded')).toBe('true')
  expect(box.querySelector('.commit-file summary code')!.textContent).toBe('vms/db01.yaml')
})

it('shows a linked commit that is older than the list on its own, and says when it does not exist', async () => {
  const old = 'fff9999' + '1'.repeat(33)
  data.details[old] = { ...DETAIL, id: old, hash: 'fff9999', runs: [], hidden: 0 }
  await render([COMMIT], [], old)
  expect(box.querySelector('.card-head')!.textContent).toBe('Commit fff9999')
  expect(hashButton('abc1234').getAttribute('aria-expanded')).toBe('false')
  expect(box.querySelectorAll('.commit-file')).toHaveLength(4)
  await act(async () => root.render(<History open="0000000" />))
  await flush()
  expect(box.querySelector('.error')!.textContent).toContain('no such commit')
})

it('leads from a file of a commit to its editor, to the file and to its own history', async () => {
  data.details.abc1234 = DETAIL
  await render([COMMIT], [])
  await click(hashButton('abc1234'))
  const links = [...box.querySelectorAll('.commit-file-links')[0].querySelectorAll('a')].map((a) => [a.textContent, a.getAttribute('href')])
  expect(links).toEqual([['Open machine db01', '#/vms/db01'], ['The file as it is now', '#/code/vms/db01.yaml'], ['History of this file', '#/history/file/vms/db01.yaml']])
})

it('shows the commits of one file only, and says so', async () => {
  Object.assign(data, { commits: [COMMIT], pending: [{ message: 'x', author: 'a', paths: ['vms/web01.yaml'] }] })
  await act(async () => root.render(<History file="vms/db01.yaml" />))
  await flush()
  expect(data.paths).toEqual(['vms/db01.yaml'])
  expect(box.textContent).toContain('Only the commits that changed vms/db01.yaml')
  expect(box.querySelector('.pending-commit')).toBeNull()
  expect(box.querySelector('.commit-log')!.textContent).toContain('proxer: add vm db01')
  expect(box.querySelector('.commit-file-links')!.textContent).toContain('The file as it is now')
})

it('offers nothing to open for a file that is gone', async () => {
  Object.assign(data, { commits: [COMMIT], pending: [], files: [] })
  await act(async () => root.render(<History file="vms/db01.yaml" />))
  await flush()
  expect(box.querySelector('.commit-file-links')!.textContent).toBe('')
  data.files = undefined
})
