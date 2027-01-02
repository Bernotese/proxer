import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AiState, Chat as ChatT, ChatCard } from '../types'
import AiCard from '../components/AiCard'
import Chat from './Chat'

const at = vi.hoisted(() => ({ ai: null as unknown, chat: null as unknown, calls: [] as unknown[][], warms: 0, writes: true }))
vi.mock('../api', () => {
  const note = (name: string, answer: () => unknown) => (...a: unknown[]) => { at.calls.push([name, ...a]); return Promise.resolve(answer()) }
  return {
    ApiError: class extends Error { status = 0 }, AI_SWITCH: '/api/ai?check=false',
    api: {
      ai: () => Promise.resolve(at.ai), aiSwitch: () => Promise.resolve(at.ai), chat: () => Promise.resolve(at.chat), subnets: () => Promise.resolve({ subnets: [{ id: 'lan', name: 'Home' }] }),
      chatWarm: () => { at.warms++; return Promise.resolve({}) }, chatSay: note('say', () => at.chat), chatConfirm: note('confirm', () => at.chat), chatDismiss: note('dismiss', () => at.chat), chatNew: note('new', () => at.chat),
      aiOn: note('on', () => ({ ...(at.ai as AiState), enabled: true, state: 'starting', step: 'Downloading the model, 3 %' })), aiOff: note('off', () => at.ai),
    },
  }
})
vi.mock('../me', () => ({ useRole: () => ({ admin: at.writes, writes: at.writes, canWrite: at.writes }) }))

const AI: AiState = { enabled: true, machine: null, old_machine: null, state: 'ready', error: '', step: '', run: null, blocked: null, keep_loaded: false, slow: null }
const CARD: ChatCard = {
  id: 'c1', kind: 'create', title: 'Create a container', action: 'Create', machine: 'web02', notes: [], warnings: [], links: [], danger: false, form: true, only_form: false, state: 'open', error: '', run: null, href: '', prompt: '', after: null,
  fields: [{ key: 'memory', label: 'Memory', value: 2, by: 'you', kind: 'number', options: [], editable: true, was: null, unit: 'GB' }, { key: 'name', label: 'Name', value: 'web02', by: 'proxer', kind: 'text', options: [], editable: true, was: null, unit: '' }],
}
const chatWith = (...cards: ChatCard[]): ChatT => ({ busy: null, since: null, entries: [{ role: 'user', text: 'a container', at: 1, cards: [] }, { role: 'assistant', text: '', at: 2, cards }] })

let root: Root, host: HTMLDivElement
const button = (label: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === label)
const type = (el: HTMLInputElement | HTMLTextAreaElement, v: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, v)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})
const click = (label: string) => act(async () => { button(label)!.click() })
const show = (el = <Chat />) => act(async () => root.render(el))

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.assign(at, { ai: AI, chat: { busy: null, since: null, entries: [] }, calls: [], warms: 0, writes: true })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })

const later = <T,>() => { let resolve!: (v: T) => void; return { promise: new Promise<T>((r) => { resolve = r }), resolve: (v: T) => resolve(v) } }

describe('Chat', () => {
  it('has the model loaded when it is opened, and again when it was idle', async () => {
    at.ai = { ...AI, state: 'starting' }
    await show()
    expect(at.warms).toBe(0)
    await act(async () => root.unmount())
    root = createRoot(host); at.ai = AI
    await show()
    expect(at.warms).toBe(1)
    await type(host.querySelector('textarea')!, 'hi')
    expect(at.warms).toBe(1)
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 5 * 60_000)
    await type(host.querySelector('textarea')!, 'hi there')
    expect(at.warms).toBe(2)
    now.mockRestore()
  })

  it('sends a question once, and keeps what is typed meanwhile', async () => {
    const wait = later<void>(), { api } = await import('../api')
    const say = vi.spyOn(api, 'chatSay').mockImplementation(async () => { await wait.promise; return at.chat as ChatT })
    await show()
    const box = host.querySelector('textarea')!
    const enter = () => act(async () => { box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })) })
    await type(box, 'first')
    await enter()
    expect(box.value).toBe('')
    await type(box, 'my next question')
    await enter()
    await act(async () => wait.resolve())
    expect(say.mock.calls).toEqual([['first']])
    expect(box.value).toBe('my next question')
    say.mockRejectedValueOnce(new Error('no answer'))
    await enter()
    expect(box.value).toBe('my next question')
    say.mockRestore()
  })

  it('does not show an old look over a newer answer', async () => {
    const old = later<ChatT>(), { api } = await import('../api')
    const look = vi.spyOn(api, 'chat').mockReturnValue(old.promise)
    at.chat = chatWith(CARD)
    await show()
    await type(host.querySelector('textarea')!, 'a container')
    await act(async () => { host.querySelector<HTMLButtonElement>('button[type=submit]')!.click() })
    await act(async () => old.resolve({ busy: null, since: null, entries: [] }))
    expect(host.textContent).toContain('Create a container')
    look.mockRestore()
  })

  it('sends a question with Enter, a line break with Shift', async () => {
    await show()
    const box = host.querySelector('textarea')!
    await type(box, ' which updates are open? ')
    const enter = (shiftKey: boolean) => act(async () => { box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey, bubbles: true, cancelable: true })) })
    await enter(true)
    expect(at.calls).toEqual([])
    await enter(false)
    expect(at.calls).toEqual([['say', 'which updates are open?']])
    expect(box.value).toBe('')
  })

  it('confirms a card with what was changed on it', async () => {
    at.chat = chatWith(CARD)
    await show()
    expect([...host.querySelectorAll('.chat-by')].map((x) => x.textContent)).toEqual(['from you', 'from Proxer'])
    await type(host.querySelector<HTMLInputElement>('.chat-fields input')!, '4')
    await click('Create')
    expect(at.calls).toEqual([['confirm', 'c1', { memory: 4 }, '']])
  })

  it('deletes only after the name was typed', async () => {
    at.chat = chatWith({ ...CARD, kind: 'delete', action: 'Delete', danger: true, form: false, fields: [] })
    await show()
    expect(button('Delete')!.disabled).toBe(true)
    await type(host.querySelector<HTMLInputElement>('.chat-typed input')!, 'web02')
    await click('Delete')
    expect(at.calls).toEqual([['confirm', 'c1', {}, 'web02']])
  })

  it('has one filled button, and a card that waits for another cannot be confirmed', async () => {
    at.chat = chatWith(CARD, { ...CARD, id: 'c2', action: 'Restart', after: 'Create a container' })
    await show()
    expect([...host.querySelectorAll('.chat-card .primary')].map((b) => b.textContent)).toEqual(['Create'])
    expect(button('Restart')!.disabled).toBe(true)
    expect(host.textContent).toContain('Waits for “Create a container”.')
  })

  it('shows the whole prompt for a large model, and copies what is left of it', async () => {
    const copied: string[] = []
    vi.stubGlobal('navigator', { clipboard: { writeText: async (t: string) => { copied.push(t) } } })
    at.chat = chatWith({ ...CARD, kind: 'missing', state: 'info', form: false, fields: [], prompt: 'Write a module\nfor web01' })
    await show()
    const text = host.querySelector<HTMLTextAreaElement>('.chat-prompt textarea')!
    expect(text.value).toBe('Write a module\nfor web01')
    await type(text, 'Write a module')
    await act(async () => { host.querySelector<HTMLButtonElement>('.chat-prompt button')!.click() })
    expect(copied).toEqual(['Write a module'])
    expect(host.querySelector('.chat-prompt button')!.textContent).toContain('Copied')
  })

  it('shows a reader the card without its buttons', async () => {
    at.writes = false; at.chat = chatWith(CARD)
    await show()
    expect(button('Create')).toBeUndefined()
    expect(host.querySelector('.chat-fields input')).toBeNull()
    expect(host.textContent).toContain('Your role can look')
  })

  it('says how to switch it on', async () => {
    at.ai = { ...AI, enabled: false, machine: null, state: 'off' }
    await show()
    expect(host.textContent).toContain('The AI mode is off')
    expect(button('Open the settings')).toBeDefined()
  })
})

describe('the switch in the settings', () => {
  const card = (admin = true) => <AiCard admin={admin} />
  it('sends no choice, and shows how far it is', async () => {
    at.ai = { ...AI, enabled: false, machine: null, state: 'off' }
    await show(card())
    await click('Switch on')
    expect(at.calls.map((c) => c[0])).toEqual(['on'])
    expect(host.textContent).toContain('Setting up')
    expect(host.textContent).toContain('Downloading the model, 3 %')
  })

  it('is for admins', async () => {
    await show(card(false))
    expect(host.textContent).toContain('Ready')
    expect(button('Switch off')).toBeUndefined()
  })
})
