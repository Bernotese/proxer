import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { CommandOpts, JobDef, WaitOpts } from '../types'
import { CommandFields, WaitFields } from '../components/FreeStepFields'
import JobEditor, { NotifyCard } from './JobEditor'
import { stepDetail } from './jobUtils'

const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))

let root: Root
let box: HTMLElement
const saved: JobDef[] = []
const text = () => document.body.textContent ?? ''
const label = (t: string) => [...document.querySelectorAll('label')].find((l) => l.textContent!.trim().startsWith(t))!
const tick = (t: string) => act(async () => { label(t).querySelector('input')!.click() })
const enter = (el: HTMLInputElement | HTMLSelectElement, value: string) => act(async () => {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
})

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  saved.length = 0
  for (const k of Object.keys(calls)) delete calls[k]
  Object.assign(calls, {
    machines: async () => [{ name: 'web01', kind: 'vm', address: '10.0.0.5', tags: [] }],
    integrations: async () => ({ integrations: [{ id: 'nas', name: 'NAS', label: 'TrueNAS', capabilities: ['nas'] }, { id: 'pbs', name: 'PBS', label: 'PBS', capabilities: ['backup'] },
      { id: 'lab', name: 'Lab', label: 'Pi-hole', capabilities: ['dns'], config: { zone: 'lab.example' } }, { id: 'npm', name: 'NPM', label: 'NPM', capabilities: ['proxy'] }] }),
    jobDefs: async () => ({ jobs: [], broken: {} }),
    nas: async () => ({ id: 'nas', nfs: [], report: null }),
    saveJobDef: async (j: unknown) => { saved.push(j as JobDef); return { job: j } },
  })
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
  await act(async () => { root.render(<JobEditor />) })
  await enter(label('ID').querySelector('input')!, 'files')
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

const button = (t: string) => [...document.querySelectorAll('button')].find((b) => b.textContent!.startsWith(t))!

it('offers the actions in groups, each with a line', () => {
  const select = label('Action').querySelector('select')!
  expect([...select.querySelectorAll('optgroup')].map((g) => g.label)).toEqual(['Machines', 'Software', 'Updates', 'Network', 'Storage and backups', 'Own steps'])
  expect(select.selectedOptions[0].textContent).toBe('Software only: Run the modules on the machines (check, then fix)')
})

it('gives a new job the ID of its name until one is typed', async () => {
  await enter(label('ID').querySelector('input')!, '')
  expect(button('Save & commit').title).toBe('Give the job a name first')
  await enter(label('Name').querySelector('input')!, 'Nightly: Update check!')
  expect(label('ID').querySelector('input')!.value).toBe('nightly-update-check')
  await enter(label('ID').querySelector('input')!, 'mine')
  await enter(label('Name').querySelector('input')!, 'Something else')
  expect(label('ID').querySelector('input')!.value).toBe('mine')
})

it('starts from a template, which can be changed, and goes back to an empty job', async () => {
  const ask = vi.fn(() => false)
  vi.stubGlobal('confirm', ask)
  await tick('Weekly upgrade')  // the id typed above would be lost
  expect(ask).toHaveBeenCalledTimes(1)
  expect(label('ID').querySelector('input')!.value).toBe('files')
  ask.mockReturnValue(true)
  await tick('Weekly upgrade')
  expect(label('ID').querySelector('input')!.value).toBe('weekly-upgrade')
  expect(text()).toContain('name the pilot machine')
  expect(button('Save & commit').disabled).toBe(true)
  await enter(label('Pilot machine').querySelector('input')!, 'web01')
  expect(text()).not.toContain('name the pilot machine')
  await act(async () => { button('Save & commit').click() })
  expect(saved[0]).toMatchObject({ id: 'weekly-upgrade', triggers: { schedules: ['0 6 * * 0'] } })
  expect(saved[0].stages[1].steps[0].options).toMatchObject({ pilot: 'web01', health_timeout: 120, prune: true })
  await tick('Empty job')
  expect(label('ID').querySelector('input')!.value).toBe('')
})

it('offers the templates once it knows what to fit them to', async () => {
  let answer = (_answer: unknown) => {}
  calls.machines = () => new Promise((r) => { answer = r })
  await act(async () => { root.render(<JobEditor key="again" />) })
  const templates = () => document.querySelector<HTMLFieldSetElement>('.job-templates')!
  expect(templates().disabled).toBe(true)
  await act(async () => { answer([{ name: 'web01', kind: 'vm', address: null, tags: [], modules: ['ssl'] }]) })
  expect(templates().disabled).toBe(false)
  await tick('Renew certificates')
  await act(async () => { button('Save & commit').click() })
  expect(saved[0].stages[1].steps[0].hosts.names).toEqual(['web01'])
})

it('never writes over a job that has the same id', async () => {
  const save = vi.fn(async (j: unknown) => ({ job: j }))
  calls.saveJobDef = save
  await act(async () => { button('Save & commit').click() })
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ id: 'files' }), true)
})

it('describes a folder on the NAS and its shares in the step', async () => {
  await enter(label('Action').querySelector('select')!, 'nas-share')
  expect(label('NAS').querySelector('select')!.value).toBe('nas')  // the only one is picked
  await enter(label('Path').querySelector('input')!, '/mnt/tank/media')
  await tick('NFS share')
  await tick('web01')
  expect(text()).toContain('/mnt/tank/media on nas, NFS for web01')
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent!.startsWith('Save & commit'))!.click() })
  const step = saved[0].stages[0].steps[0]
  expect(step).toMatchObject({ action: 'nas-share', target: 'nas', options: { path: '/mnt/tank/media', nfs: { machines: ['web01'], access: 'squash' } } })
  expect(step.options.nfs).not.toHaveProperty('path')
})

it('sets how many backups stay in the step of one backup server', async () => {
  await enter(label('Action').querySelector('select')!, 'pbs-apply')
  expect(text()).toContain('Pick one connection')
  await enter(label('Connection').querySelector('select')!, 'pbs')
  await tick('Set here how many')
  await enter(label('Connection').querySelector('select')!, '')  // every connection: the numbers go with it
  await enter(label('Connection').querySelector('select')!, 'pbs')
  await tick('Set here how many')
  await enter(label('Days').querySelector('input')!, '14')
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent!.startsWith('Save & commit'))!.click() })
  const step = saved[0].stages[0].steps[0]
  expect(step.options).toEqual({ keep: { last: 0, daily: 14, weekly: 4, monthly: 3, yearly: 0 } })
  expect(stepDetail(step)).toBe('keeps 14 days, 4 weeks, 3 months')
})

const saveJob = async () => {
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent!.startsWith('Save & commit'))!.click() })
  return saved[0].stages[0].steps[0]
}

it('describes a DNS record that follows a machine', async () => {
  await enter(label('Action').querySelector('select')!, 'dns-record')
  await enter(label('Name').querySelector('input')!, 'files')  // the job's own name
  const name = [...document.querySelectorAll<HTMLInputElement>('input')].find((i) => i.placeholder === 'nas')!
  await enter(name, 'www')
  await enter(label('Machine').querySelector('select')!, 'web01')
  const step = await saveJob()
  expect(step).toMatchObject({ action: 'dns-record', target: 'lab', options: { name: 'www', vm: 'web01' } })
  expect(stepDetail(step)).toContain('www')
})

it('describes a proxy host without what has its default', async () => {
  await enter(label('Action').querySelector('select')!, 'proxy-host')
  const domains = [...document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input, textarea')].find((i) => i.placeholder === 'git.example.com')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(domains), 'value')!.set!.call(domains, 'git.lab.example')
    domains.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await enter(label('Machine').querySelector('select')!, 'web01')
  await enter(label('Port').querySelector('input')!, '3000')
  const step = await saveJob()
  expect(step).toMatchObject({ action: 'proxy-host', target: 'npm' })
  expect(step.options).toEqual({ domains: ['git.lab.example'], vm: 'web01', forward_port: 3000 })
})

const type = async (el: HTMLInputElement | HTMLTextAreaElement, text: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')!.set!.call(el, text)
  el.dispatchEvent(new Event('input', { bubbles: true }))
})

it('takes own commands with their variables', async () => {
  await enter(label('Action').querySelector('select')!, 'command')
  await type(label('Commands').querySelector('textarea')!, 'systemctl stop app\necho "$TOKEN"')
  const env = () => label('More variables').querySelector('textarea')!
  await type(env(), 'TOKEN=${secret:app/token}\nA=b=c\noops')
  expect(env().value).toContain('oops')
  expect(label('More variables').textContent).toContain('Not saved, no “=” in it: oops')
  const step = await saveJob()
  expect(step.options).toEqual({ run: 'systemctl stop app\necho "$TOKEN"', env: { TOKEN: '${secret:app/token}', A: 'b=c' } })
  expect(stepDetail(step)).toContain('systemctl stop app')
})

it('calls a URL and waits for a port', async () => {
  await enter(label('Action').querySelector('select')!, 'http')
  await type(label('URL').querySelector('input')!, 'https://example.com/x')
  await enter(label('Method').querySelector('select')!, 'POST')
  await type(label('Headers').querySelector('textarea')!, 'Accept: text/plain')
  await type(label('Good answers').querySelector('input')!, '200, 3XX')
  const step = await saveJob()
  expect(step.options).toEqual({ url: 'https://example.com/x', method: 'POST', headers: { Accept: 'text/plain' }, expect: [200, '3xx'] })
  expect(stepDetail(step)).toBe('POST https://example.com/x')
  await enter(label('Action').querySelector('select')!, 'wait')
  await type(label('Machine or address').querySelector('input')!, 'db01')
  await type(label('Port').querySelector('input')!, '5432')
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent!.startsWith('Save & commit'))!.click() })
  const second = saved[1].stages[0].steps[0]
  expect(second.options).toEqual({ host: 'db01', port: 5432 })
  expect(stepDetail(second)).toBe('until db01, port 5432 answers')
})

it('keeps a variable of several lines while others change, and the URL mode while the URL is empty', async () => {
  const seen: unknown[] = []
  function Both() {
    const [c, setC] = useState<CommandOpts>({ run: 'x', env: { MESSAGE: 'first\nsecond', A: '1' } })
    const [w, setW] = useState<WaitOpts>({ url: 'https://a.example' })
    return <><CommandFields o={c} params={[]} onChange={(o) => { seen.push(o.env); setC(o) }} /><WaitFields o={w} vms={[]} onChange={setW} /></>
  }
  await act(async () => { root.render(<Both />) })
  const env = () => label('More variables').querySelector('textarea')!
  expect(env().value).toBe('A=1')
  await type(env(), 'A=1\nOTHER=x')
  expect(seen.at(-1)).toEqual({ MESSAGE: 'first\nsecond', A: '1', OTHER: 'x' })
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent === 'Remove MESSAGE')!.click() })
  expect(seen.at(-1)).toEqual({ A: '1', OTHER: 'x' })
  const url = label('URL').querySelector('input')!
  await type(url, '')
  expect(label('URL').querySelector('input')).toBe(url)
  await type(url, 'https://b.example')
  expect(url.value).toBe('https://b.example')
})

it('shows which channels tell about the job and keeps no Discord form of its own', async () => {
  const ch = (name: string, events: string[]) => ({ type: 'discord', name, events, secret: 'discord/ops', mention: null })
  calls.settings = async () => ({ notifications: [ch('ops', ['run_failed']), ch('jobs', [])] })
  const base = { id: 'files', notify: { discord: { webhook_secret: 'discord/old', on: ['failure'] }, channels: [{ channel: 'jobs', on: ['success'] }, { channel: 'gone', on: ['failure'] }] } } as unknown as JobDef
  let now = base
  function Host() {
    const [jd, setJd] = useState(base)
    now = jd
    return <NotifyCard jd={jd} set={(p) => setJd({ ...jd, ...p })} />
  }
  await act(async () => { root.render(<Host />) })
  expect(text()).toContain('hears of failed runs of every job anyway')
  expect(text()).toContain('no longer in the settings')
  expect(text()).not.toContain('just for this job')
  expect(document.querySelector('a[href="#/notifications"]')).toBeTruthy()
  await tick('ops')
  expect(now.notify.channels.map((c) => c.channel)).toEqual(['jobs', 'gone', 'ops'])
  expect(text()).toContain('discord/old')
  await act(async () => { [...document.querySelectorAll('button')].find((b) => b.textContent === 'Remove it')!.click() })
  expect(now.notify.discord).toBeNull()
})
