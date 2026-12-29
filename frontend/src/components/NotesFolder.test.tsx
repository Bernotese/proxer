// @vitest-environment happy-dom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MeContext } from '../me'
import type { Me, NotesFolderStatus } from '../types'
import NotesFolder, { found, state } from './NotesFolder'

const api = vi.hoisted(() => ({ notesFolder: vi.fn(), saveNotesFolder: vi.fn(), testNotesFolder: vi.fn(), writeNotesFolder: vi.fn(), choosePages: vi.fn(), newNotesKey: vi.fn(), forgetNotesHostKeys: vi.fn() }))
const question = vi.hoisted(() => ({ ask: vi.fn() }))
vi.mock('../api', () => ({ api }))
vi.mock('./Confirm', () => question)
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })

const s: NotesFolderStatus = {
  enabled: true, machine: 'files', path: '/srv/vault', url: null, branch: 'main', public_key: 'ssh-ed25519 AAAA proxer-documentation', host_keys: [], writing: false, pending: false, next: null,
  last: { at: 1, ok: true, kind: null, message: '', written: 2, archived: 1 },
  waiting: [], mine: [], left: [], machines: [{ name: 'files', kind: 'vm' }, { name: 'pi', kind: 'host' }],
}
const none = { ...s, enabled: false, machine: null, path: '', last: null }
let root: Root
const show = (st: NotesFolderStatus, admin = true) => {
  api.notesFolder.mockResolvedValue(st)
  return act(async () => root.render(<MeContext value={{ admin, role: admin ? 'admin' : 'viewer', scope: admin ? 'admin' : 'read' } as Me}><NotesFolder /></MeContext>))
}
const button = (label: string) => [...document.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent) === label)!
const press = (label: string) => act(async () => button(label).click())
const text = () => document.body.textContent
const fill = (el: HTMLInputElement | HTMLSelectElement, v: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, v)
  el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
})

beforeEach(() => { root = createRoot(document.body.appendChild(document.createElement('div'))) })
afterEach(() => { act(() => root.unmount()); document.body.innerHTML = ''; vi.resetAllMocks() })

it('tests a folder before it is switched on', async () => {
  await show(none)
  await press('Choose a vault')
  expect(button('Switch on').disabled).toBe(true)
  await fill(document.querySelector('select')!, 'pi')
  await fill(document.querySelector('.modal input')!, '/srv/x')
  api.testNotesFolder.mockResolvedValue({ ok: false, message: 'The folder does not exist.' })
  await press('Switch on')
  expect(api.testNotesFolder).toHaveBeenCalledWith({ machine: 'pi', path: '/srv/x', url: null, branch: 'main' })
  expect(api.saveNotesFolder).not.toHaveBeenCalled()
  expect(text()).toContain('The folder does not exist.')
  api.testNotesFolder.mockResolvedValue({ ok: true, message: '', owner: 'sam', obsidian: true })
  api.saveNotesFolder.mockResolvedValue({ ...s, machine: 'pi', path: '/srv/x' })
  await press('Switch on')
  expect(api.saveNotesFolder).toHaveBeenCalledWith({ enabled: true, machine: 'pi', path: '/srv/x', url: null, branch: 'main' })
  expect(document.querySelector('.modal')).toBeNull()
  expect(text()).toContain('/srv/x/Homelab')
})

it('sets up a git repository', async () => {
  await show(none)
  await press('Choose a vault')
  await press('Git repository')
  expect(text()).toContain('proxer-documentation')
  const [url, branch, inside] = document.querySelectorAll<HTMLInputElement>('.modal input')
  await fill(url, 'https://git.example/x.git')
  expect(button('Switch on').disabled).toBe(true)
  await fill(url, 'git@git.example:me/vault.git')
  await fill(branch, '')
  await fill(inside, 'notes')
  const place = { machine: null, path: 'notes', url: 'git@git.example:me/vault.git', branch: 'main' }
  api.testNotesFolder.mockResolvedValue({ ok: true, message: '', owner: null, empty: true })
  await press('Test')
  expect(api.testNotesFolder).toHaveBeenCalledWith(place)
  expect(text()).toContain('Proxer can write there. The repository is empty.')
  api.saveNotesFolder.mockResolvedValue({ ...s, ...place })
  await press('Switch on')
  expect(api.saveNotesFolder).toHaveBeenCalledWith({ enabled: true, ...place })
  expect(text()).toContain('git@git.example:me/vault.git main/notes/Homelab')
})

it('asks before Proxers version replaces one, and not before a page is kept', async () => {
  await show({ ...s, waiting: [{ path: 'Homelab/a.md', why: 'changed', since: 1 }, { path: 'Homelab/b.md', why: 'deleted', since: 1 }] })
  expect(text()).toContain('2 pages wait for you')
  expect(button('Leave it out: Homelab/b.md')).toBeTruthy()
  question.ask.mockResolvedValue(false)
  await press("Use Proxer's version: Homelab/a.md")
  expect(api.choosePages).not.toHaveBeenCalled()
  question.ask.mockResolvedValue(true)
  api.choosePages.mockResolvedValue({ ...s, mine: ['Homelab/a.md'] })
  await press("Use Proxer's version of all")
  expect(api.choosePages).toHaveBeenCalledWith(['Homelab/a.md', 'Homelab/b.md'], false)
  await show({ ...s, waiting: [{ path: 'Homelab/a.md', why: 'changed', since: 1 }] })
  expect(text()).toContain('You keep one page')
})

it('offers to write everything again only when all pages are gone', async () => {
  await show({ ...s, last: { ...s.last!, ok: false, kind: 'missing', message: 'The folder does not exist.' }, next: 99 })
  expect(button('Write all pages again')).toBeUndefined()
  expect(text()).toContain('next attempt')
  await act(async () => root.unmount())
  root = createRoot(document.body.appendChild(document.createElement('div')))
  await show({ ...s, last: { ...s.last!, ok: false, kind: 'gone', message: 'None of the pages is there.' } })
  question.ask.mockResolvedValue(true)
  api.writeNotesFolder.mockResolvedValue(s)
  await press('Write all pages again')
  expect(api.writeNotesFolder).toHaveBeenCalledWith(true)
})

it('shows everybody else the state without a button', async () => {
  await show({ ...s, waiting: [{ path: 'Homelab/a.md', why: 'gone', since: 1 }], left: ['Homelab/c.md'], mine: ['Homelab/d.md'] }, false)
  expect(document.querySelectorAll('button')).toHaveLength(0)
  expect(document.querySelector('[role=alert]')!.textContent).toContain('may hold the value of a secret')
  await act(async () => root.unmount())
  root = createRoot(document.body.appendChild(document.createElement('div')))
  await show(none, false)
  expect(text()).toBe('')
})

it('says how it is in a sentence', () => {
  expect(state(s)).toEqual({ tone: 'ok', text: 'Up to date (last time: 2 pages written, 1 archived)' })
  expect(state({ ...s, pending: true }).tone).toBe('busy')
  expect(state({ ...s, last: { ...s.last!, ok: false, kind: 'off', message: 'x' } }).tone).toBe('warn')
  expect(state({ ...s, enabled: false }).text).toBe('Switched off')
  expect(found({ ok: true, message: '', owner: 'sam', empty: true })).toContain('is it mounted?')
  expect(found({ ok: true, message: '', owner: 'sam', homelab: true })).toContain('stay as they are')
})
