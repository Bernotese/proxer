import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { SecretEnv } from '../types'
import { EnvEditor } from './Secrets'

const calls = vi.hoisted(() => ({ uses: [] as { kind: string; id: string }[] | Error, deleted: [] as string[], asked: [] as [string, { usedBy?: string[] }][], yes: true }))
vi.mock('../api', () => ({
  api: {
    envSubjects: async () => ({ roles: [], users: [], tokens: [] }),
    envUses: async () => { if (calls.uses instanceof Error) throw calls.uses; return { uses: calls.uses } },
    deleteEnv: async (id: string) => { calls.deleted.push(id); return { ok: true } },
  },
}))
vi.mock('../components/Confirm', () => ({ ask: async (text: string, q: { usedBy?: string[] }) => { calls.asked.push([text, q]); return calls.yes } }))

const LAB = { id: 'lab', name: 'Lab', description: '', color: 'teal', jobs: true, access: [], count: 0, system: false } as unknown as SecretEnv
let root: Root
let box: HTMLElement
let saved = 0
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const remove = async () => {
  await act(async () => root.render(<EnvEditor initial={LAB} onClose={() => {}} onSaved={() => { saved += 1 }} />))
  await flush()
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent === 'Remove environment')!.click() })
  await flush()
}

beforeEach(() => {
  Object.assign(calls, { uses: [], deleted: [], asked: [], yes: true })
  saved = 0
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

it('lists what still names an environment before it is removed', async () => {
  calls.uses = [{ kind: 'vm', id: 'db-01' }, { kind: 'baseline', id: 'baseline' }, { kind: 'job', id: 'nightly' }]
  calls.yes = false
  await remove()
  expect(calls.asked).toHaveLength(1)
  expect(calls.asked[0][0]).toBe('Remove the environment Lab? What still names it cannot generate its secret there any more.')
  expect(calls.asked[0][1].usedBy).toEqual(['machine db-01', 'baseline', 'job nightly'])
  // the answer was no
  expect(calls.deleted).toEqual([])
  expect(saved).toBe(0)
})

it('asks plainly when nothing names it, and also when that could not be read', async () => {
  await remove()
  expect(calls.asked[0]).toEqual(['Remove the environment Lab?', expect.objectContaining({ usedBy: [] })])
  expect(calls.deleted).toEqual(['lab'])
  expect(saved).toBe(1)
  calls.uses = new Error('boom')
  await remove()
  expect(calls.asked[1][0]).toBe('Remove the environment Lab?')
  expect(calls.deleted).toEqual(['lab', 'lab'])
})
