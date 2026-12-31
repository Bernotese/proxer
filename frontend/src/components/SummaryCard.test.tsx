import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DailySummary, NotifyChannel } from '../types'
import { SummaryCard } from './SummaryCard'

const calls = vi.hoisted(() => ({ asked: [] as string[], sent: 0 }))
vi.mock('../api', () => ({ api: {
  summary: (language: string) => {
    calls.asked.push(language)
    return Promise.resolve({ title: 'Daily summary: 1 urgent', quiet: false, next: null, last: null, channels: [], counts: { bad: 1, soon: 0, info: 0 },
      facts: [{ level: 'bad', kind: 'job', machine: null, text: 'The job “Nightly” failed.', href: '#/jobs/1' }] })
  },
  sendSummary: () => { calls.sent++; return Promise.resolve({ channels: ['ops'] }) },
} }))

let root: Root, host: HTMLElement
let conf: DailySummary | undefined, channels: NotifyChannel[]
function Page({ dirty }: { dirty: boolean }) {
  const [c, setC] = useState<DailySummary | undefined>(undefined)
  const [ch, setCh] = useState<NotifyChannel[]>([{ type: 'discord', name: 'ops', secret: 'discord/ops', events: ['drift'] }])
  conf = c; channels = ch
  return <SummaryCard conf={c} channels={ch} admin dirty={dirty} epoch={0} preview onChange={setC} onChannels={setCh} />
}
const button = (text: string) => Array.from(document.querySelectorAll('button')).find((b) => b.textContent === text)!
const box = (text: string) => Array.from(document.querySelectorAll('label')).find((l) => l.textContent!.includes(text))!.querySelector('input')!

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  calls.asked = []; calls.sent = 0
  host = document.createElement('div'); document.body.append(host)
  root = createRoot(host)
  await act(async () => root.render(<Page dirty={false} />))
})
afterEach(async () => { await act(async () => root.unmount()); host.remove() })

describe('SummaryCard', () => {
  it('switches it on and picks a channel through its events', async () => {
    await act(async () => box('Once a day').click())
    expect(conf).toEqual({ enabled: true, time: '07:30', language: 'en', only_problems: false })
    expect(host.textContent).toContain('Choose a channel')
    expect(button('Send now').disabled).toBe(true)
    await act(async () => box('ops').click())
    expect(channels[0].events).toEqual(['drift', 'summary'])
    await act(async () => button('Send now').click())
    expect(calls.sent).toBe(1)
    expect(host.textContent).toContain('On its way to ops')
    await act(async () => root.render(<Page dirty />))
    expect(button('Send now').disabled).toBe(true)
  })

  it('shows what it would say', async () => {
    await act(async () => button('Show it now').click())
    expect(calls.asked).toEqual(['en'])
    expect(host.querySelector('a[href="#/jobs/1"]')!.textContent).toBe('The job “Nightly” failed.')
  })
})
