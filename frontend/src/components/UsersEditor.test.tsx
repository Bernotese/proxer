import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Baseline, LoginUser } from '../types'

const startJob = vi.fn()
vi.mock('../api', () => ({ api: { startJob: (...a: unknown[]) => startJob(...a) } }))
const { ServiceLogin, UsersEditor } = await import('./UsersEditor')

let root: Root
let host: HTMLElement
let now: LoginUser[] | null | undefined
function Editor({ start, baseline }: { start: LoginUser[] | null; baseline?: Baseline }) {
  const [v, setV] = useState(start)
  now = v
  return <UsersEditor value={v} onChange={setV} baseline={baseline} name="web01" />
}
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent!.includes(text))
const click = (el: Element | undefined) => act(async () => { (el as HTMLElement).click() })
const alice = { name: 'alice', ssh_keys: ['ssh-ed25519 AAAA alice'], sudo: true }
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  startJob.mockReset().mockResolvedValue({ id: 'r1' })
  host = document.body.appendChild(document.createElement('div'))
  root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })

it('keeps an untouched area apart from an emptied one', async () => {
  await act(async () => root.render(<Editor start={null} />))
  await click(button('Add a user'))
  expect(now).toEqual([{ name: '', ssh_keys: [], sudo: false }])
  await click(button('Remove'))
  expect(now).toBeNull()
  await act(async () => root.render(<Editor key="2" start={[alice]} />))
  await click(button('Remove'))
  expect(now).toEqual([])
  expect(host.textContent).toContain('removes the accounts')
})

it('names the accounts of the baseline that this machine does not replace', async () => {
  const baseline: Baseline = { enabled: true, modules: [], exclude: [], users: [alice, { ...alice, name: 'bob' }] }
  await act(async () => root.render(<Editor start={[alice]} baseline={baseline} />))
  expect(host.textContent).toContain('From the baseline: bob.')
  await act(async () => root.render(<Editor start={[alice]} baseline={{ ...baseline, exclude: ['web01'] }} />))
  expect(host.textContent).not.toContain('From the baseline')
})

it('has no field for the login of Proxer, only the way from an older one', async () => {
  await act(async () => root.render(<ServiceLogin name="web01" user="proxer" />))
  expect(host.querySelectorAll('input, button')).toHaveLength(0)
  await act(async () => root.render(<ServiceLogin name="web01" user="debian" />))
  await click(button('Move it to proxer'))
  expect(startJob).toHaveBeenCalledWith('service-user', 'web01')
})
