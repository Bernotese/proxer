import { act } from 'react'
import { ConfirmHost } from '../components/Confirm'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Deletion } from '../types'
import Deletions from './Deletions'

const srv = vi.hoisted(() => ({ rows: [] as unknown[], decided: [] as string[], answer: {} as Record<string, unknown>, refuse: '' }))
vi.mock('../api', () => ({ api: {
  deletions: async () => srv.rows,
  decideDeletion: async (what: string, id: string) => { srv.decided.push(`${what} ${id}`); if (srv.refuse) throw new Error(srv.refuse); return srv.answer },
} }))

const del = (id: string, over: Partial<Deletion> = {}): Deletion => ({
  id, status: 'waiting', title: `Destroy ${id} on Proxmox`, lines: [`${id}: VM 100 on pve. Disks: scsi0: 20 GB on local-lvm`], notes: [], request: 'POST /api/jobs', token: 'agent',
  created: 1_800_000_000, expires: 1_800_086_400, decided: null, decided_by: null, run: null, error: null, can_decide: true, ...over })

let root: Root, box: HTMLElement
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 5)) })
const show = async (...rows: Deletion[]) => { srv.rows = rows; await act(async () => root.render(<><Deletions /><ConfirmHost /></>)); await flush() }
const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent === text)
/** The button on the card, then the same words in the question that follows. */
const approve = async () => {
  await act(async () => button('Approve and delete')!.click()); await flush()
  await act(async () => document.querySelector<HTMLButtonElement>('[role="dialog"] button[type="submit"]')!.click()); await flush()
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.assign(srv, { decided: [], answer: {}, refuse: '' })
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('says what goes and sends the decision', async () => {
  await show(del('web01'))
  expect(box.querySelector('.deletion')!.textContent).toContain('Disks: scsi0: 20 GB on local-lvm')
  expect(box.querySelector('.deletion')!.textContent).toContain('token agent')
  srv.rows = [del('web01', { status: 'done', decided: 1_800_000_100, decided_by: 'user:ada', run: 'r1', can_decide: false })]
  await approve()
  expect(srv.decided).toEqual(['approve web01'])
  expect(box.querySelector('.deletion')).toBeNull()
  expect(box.querySelector('td a')!.getAttribute('href')).toBe('#/jobs/r1')
  expect(box.textContent).toContain('approved by ada')
})

it('rejects, and shows why an approval did not go through', async () => {
  await show(del('web01'))
  await act(async () => button('Reject')!.click()); await flush()
  expect(srv.decided).toEqual(['reject web01'])
  srv.answer = { status: 'changed', error: 'it would delete something else now than what was shown' }
  await approve()
  expect(box.querySelector('[role="alert"]')!.textContent).toContain('Nothing was deleted')
  srv.refuse = 'another run is in progress'
  await approve()
  expect(box.querySelector('[role="alert"]')!.textContent).toContain('another run is in progress')
})

it('offers no decision to an account that may not decide, and says when nothing waits', async () => {
  await show(del('web01', { can_decide: false }))
  expect(button('Approve and delete')).toBeUndefined()
  expect(box.textContent).toContain('Your role cannot decide this.')
  await show(del('web01', { status: 'expired', can_decide: false }))
  await act(async () => root.unmount()); root = createRoot(box)
  await show()
  expect(box.textContent).toContain('Nothing waits for you')
})

it('asks once more before an approval, with what goes, and a no changes nothing', async () => {
  await show(del('web01'))
  await act(async () => button('Approve and delete')!.click()); await flush()
  const dialog = document.querySelector('[role="dialog"]')!
  expect(dialog.querySelector('h2')!.textContent).toBe('Destroy web01 on Proxmox?')
  expect(dialog.textContent).toContain('Asked for by the token agent')
  expect(dialog.textContent).toContain('web01: VM 100 on pve. Disks: scsi0: 20 GB on local-lvm')
  await act(async () => [...dialog.querySelectorAll('button')].find((b) => b.textContent === 'Cancel')!.click()); await flush()
  expect(srv.decided).toEqual([])
  expect(document.querySelector('[role="dialog"]')).toBeNull()
})
