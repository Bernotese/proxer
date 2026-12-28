import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { SecretApproval } from '../types'
import { SecretApprovals } from './SecretApprovals'

const calls = vi.hoisted(() => ({ list: vi.fn(), decide: vi.fn() }))
vi.mock('../api', () => ({ api: { secretApprovals: calls.list, decideSecretUse: calls.decide } }))

const use = (over: Partial<SecretApproval>): SecretApproval => ({
  place: 'web01', module: 'app', secret: 'prod/db', version: 'v1', state: 'approved', by: 'user:admin', at: 1, host: false, can_approve: true, ...over,
})
let root: Root
let box: HTMLElement
const opened = vi.fn()
const buttons = (text: string) => [...box.querySelectorAll('button')].filter((b) => b.textContent === text)
const show = () => act(async () => root.render(<SecretApprovals onOpen={opened} />))

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.clearAllMocks()
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('shows open uses first and approves the version that was listed', async () => {
  const changed = use({ state: 'changed', version: 'v2' })
  calls.list.mockResolvedValueOnce([use({ place: '_baseline' }), changed]).mockResolvedValue([use({ place: '_baseline' }), use({ version: 'v2' })])
  calls.decide.mockResolvedValue({})
  await show()
  expect(opened).toHaveBeenLastCalledWith(1)
  expect(box.querySelectorAll('tbody tr')).toHaveLength(1)
  expect(box.textContent).toContain('changed')
  await act(async () => buttons('Approve')[0].click())
  expect(calls.decide).toHaveBeenCalledWith('approve', changed)
  expect(opened).toHaveBeenLastCalledWith(0)
  expect(box.textContent).toContain('Every use of a secret is approved.')
})

it('keeps the reason when an approval is refused, and offers nothing to those who may not decide', async () => {
  calls.list.mockResolvedValue([use({ state: 'missing' }), use({ place: 'db02', state: 'missing', can_approve: false })])
  calls.decide.mockRejectedValue(new Error('the module changed since the list was loaded'))
  await show()
  expect(buttons('Approve')).toHaveLength(1)
  await act(async () => buttons('Approve')[0].click())
  expect(box.querySelector('[role=alert]')?.textContent).toContain('changed since the list')
  expect(buttons('Approve')[0].disabled).toBe(false)
})

it('leads to where a secret is used: a machine, a host, a job, an app or the baseline', async () => {
  calls.list.mockResolvedValue([use({ state: 'missing' }), ...['_job.nightly', '_app.paperless', '_baseline'].map((place) => use({ place, state: 'missing' })),
    use({ place: 'nas01', host: true, state: 'missing' })])
  await show()
  const links = [...box.querySelectorAll('tbody tr')].map((tr) => { const a = tr.querySelectorAll('td')[2].querySelector('a')!; return [a.textContent, a.getAttribute('href')] })
  expect(links).toEqual([['web01', '#/vms/web01'], ['job nightly', '#/jobs/def/nightly'], ['app paperless', '#/apps/paperless'], ['baseline', '#/modules'], ['nas01', '#/hosts/nas01']])
})
