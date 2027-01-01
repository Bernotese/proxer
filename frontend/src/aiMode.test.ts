import { describe, expect, it } from 'vitest'
import { changedValues, nextLook, valueText } from './aiMode'
import type { ChatCard, ChatField } from './types'

const field = (key: string, value: ChatField['value'], more: Partial<ChatField> = {}): ChatField =>
  ({ key, label: key, value, by: 'proxer', kind: 'text', options: [], editable: true, was: null, unit: '', ...more })
const card = (fields: ChatField[], state: ChatCard['state'] = 'open') => ({ fields, state }) as ChatCard

describe('values of a card', () => {
  it('sends only what differs from the card, numbers as numbers', () => {
    const c = card([field('name', 'web02'), field('memory', 2, { kind: 'number' }), field('cores', 2, { kind: 'number' }), field('disk', 8, { kind: 'number', editable: false })])
    expect(changedValues(c, {})).toEqual({})
    expect(changedValues(c, { name: 'web02', memory: '4', cores: '2', disk: '99' })).toEqual({ memory: 4 })
    // what is no number goes as it is: the server says what is wrong with it
    expect(changedValues(c, { memory: 'four', cores: '' })).toEqual({ memory: 'four', cores: '' })
  })

  it('reads with its unit and the words of its choice', () => {
    expect(valueText(field('memory', 2, { unit: 'GB' }))).toBe('2 GB')
    expect(valueText(field('net', 'lan', { options: [{ value: '', label: 'DHCP' }, { value: 'lan', label: 'Home' }] }))).toBe('Home')
    expect(valueText(field('net', null, { options: [{ value: '', label: 'DHCP' }] }))).toBe('DHCP')
    expect(valueText(field('x', null))).toBe('–')
  })
})

describe('when the chat is asked again', () => {
  const chat = (busy: string | null, ...states: ChatCard['state'][]) => ({ busy, entries: [{ cards: states.map((s) => card([], s)) }] })
  it('is soon for an answer, later for a run, and not at all when nothing goes on', () => {
    expect(nextLook(null)).toBeNull()
    expect(nextLook(chat('Thinking'))).toBe(1000)
    expect(nextLook(chat(null, 'open', 'running'))).toBe(2500)
    expect(nextLook(chat(null, 'open', 'done', 'failed', 'dismissed', 'info'))).toBeNull()
  })
})
