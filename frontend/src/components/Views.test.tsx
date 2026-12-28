import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { MeContext } from '../me'
import type { Deletion, Me } from '../types'
import { DeletionsWait, RolloutViews } from './Views'

const user = { kind: 'user', name: 'a', role: 'admin', scope: 'admin', admin: true } as Me
const limited = { ...user, admin: false, role: 'operator', machines: [{}] } as unknown as Me
const del = (title: string, over: Partial<Deletion> = {}) => ({ id: title, title, token: 'agent', status: 'waiting', can_decide: true, lines: [], notes: [], ...over }) as unknown as Deletion

let root: Root, box: HTMLDivElement
const show = async (rows: Deletion[], me = user) => {
  vi.spyOn(api, 'deletions').mockResolvedValue(rows)
  await act(async () => { root.render(<MeContext.Provider value={me}><DeletionsWait /><RolloutViews at="drift" vm="web 01" /></MeContext.Provider>) })
  await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
}
const links = () => [...box.querySelectorAll('.segmented a')].map((a) => [a.textContent, a.getAttribute('href')])
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); box = document.createElement('div'); document.body.append(box); root = createRoot(box) })
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('Rollout, drift and deletions', () => {
  it('has no word about deletions where nothing ever waited, and keeps the machine', async () => {
    await show([])
    expect(links()).toEqual([['Rollout', '#/rollout/web%2001'], ['Drift', '#/rollout/~drift/web%2001']])
    expect(box.querySelector('[aria-current="page"]')!.textContent).toBe('Drift')
    expect(box.textContent).not.toContain('Decide')
  })
  it('names what waits for this person', async () => {
    await show([del('Destroy web'), del('Destroy db', { status: 'rejected' })])
    expect(links()[2]).toEqual(['Deletions (1)', '#/rollout/~deletions'])
    expect(box.querySelector('.wait-line')!.textContent).toContain('Waits for you: Destroy web asked for by the token agent')
  })
  it('does not ask somebody who cannot decide, or who reaches some machines only', async () => {
    await show([del('Destroy web', { can_decide: false })])
    expect(box.querySelector('.wait-line')).toBeNull()
    await act(async () => root.unmount()); root = createRoot(box)
    await show([del('Destroy web')], limited)
    expect(box.querySelector('.wait-line')).toBeNull()
    expect(links()).toHaveLength(2)
  })
})
