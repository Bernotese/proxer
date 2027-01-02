import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import { forget, keep, age } from '../answers'
import type { Job } from '../types'
import { attention } from './dashboardUtils'
import Updates, { NasUpdatesCard } from './Updates'
import { stampOf } from '../time'

// Every call of the page and of the components inside it. One that a test did not set never answers.
const calls = vi.hoisted(() => ({}) as Record<string, (...args: unknown[]) => Promise<unknown>>)
vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: new Proxy({}, { get: (_, method: string) => (...args: unknown[]) => (calls[method] ? calls[method](...args) : new Promise(() => {})) }),
}))
/** `may`: the machines the account may start runs on; null = all */
const who = vi.hoisted(() => ({ limited: false, admin: true, may: null as string[] | null }))
vi.mock('../me', () => ({ useRole: () => {
  const can = (n: string) => !who.may || who.may.includes(n)
  return { canWrite: !who.may, can, canOn: (all: string[]) => all.length > 0 && all.every(can), role: 'admin', ...who }
} }))

const run = (status: string) => ({ id: '0a1b2c3d4e5f', action: 'updates', target: null, status }) as unknown as Job

let root: Root
let box: HTMLElement
/** The answers of GET /api/jobs/0a1b2c3d4e5f, in order; the last one is repeated. */
let answers: (() => Promise<Job>)[]
let asked: number
let started: number
let loads: number

const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent!.startsWith(text))!
const link = () => box.querySelector<HTMLAnchorElement>('a[href="#/jobs/0a1b2c3d4e5f"]')
const lostBadge = () => [...box.querySelectorAll('.badge')].find((b) => b.textContent === 'connection lost, retrying…')
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const startCheck = async () => { await act(async () => { button('Check all for updates').click() }); await wait(0) }
const offline = () => Promise.reject(new TypeError('Failed to fetch'))

beforeEach(async () => {
  vi.useFakeTimers()
  forget()
  Object.assign(who, { limited: false, admin: true, may: null })
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  for (const k of Object.keys(calls)) delete calls[k]
  answers = [async () => run('running')]
  asked = started = loads = 0
  Object.assign(calls, {
    machines: async () => { loads++; return [{ name: 'web01', kind: 'vm' }] },
    updates: async () => ({ vms: {} }), vulns: async () => ({ vms: {} }),
    startJob: async () => { started++; return run('queued') },
    job: () => answers[Math.min(asked++, answers.length - 1)](),
  })
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  await act(async () => root.render(<Updates />))
  await wait(0)
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('whether anything looks for updates by itself', () => {
  const again = async (on: boolean) => {
    calls.checks = async () => ({ checks: [{ id: 'updates', on }] })
    await act(async () => root.render(<Updates key={String(on)} />))
    await wait(0)
  }
  it('is said on the page when the check is switched off, with the way to Checks for who may not change it', async () => {
    who.admin = false
    expect(box.textContent).not.toContain('Nothing looks for updates by itself')
    await again(false)
    expect(box.textContent).toContain('Nothing looks for updates by itself')
    expect(box.querySelector('.page-head a[href="#/checks"]')).not.toBeNull()
    expect(button('Check every')).toBeUndefined()
    await again(true)
    expect(box.textContent).not.toContain('Nothing looks for updates by itself')
  })

  it('is switched on with one press, which also starts a check', async () => {
    await again(false)
    let saved: Record<string, unknown> | undefined
    Object.assign(calls, {
      settings: async () => ({ updates_interval_hours: 0, parallel_runs: 3 }),
      saveSettings: async (s: unknown) => { saved = s as Record<string, unknown>; return s },
      checks: async () => ({ checks: [{ id: 'updates', on: true, setting: { value: 6 }, next: 1_800_000_000 }] }),
    })
    await act(async () => { button('Check every 6 hours').click() })
    await wait(0)
    expect(saved).toEqual({ updates_interval_hours: 6, parallel_runs: 3 })
    expect(started).toBe(1)
    expect(link()).not.toBeNull()
    expect(box.textContent).toContain(`Checked every 6 hours, next ${stampOf(1_800_000_000)}`)
    expect(button('Check every')).toBeUndefined()
  })

  it('stays off when it could not be saved, and starts nothing', async () => {
    await again(false)
    Object.assign(calls, { settings: async () => ({ updates_interval_hours: 0 }), saveSettings: () => Promise.reject(new Error('git is locked')) })
    await act(async () => { button('Check every 6 hours').click() })
    await wait(0)
    expect(box.querySelector('[role="alert"]')!.textContent).toContain('git is locked')
    expect(started).toBe(0)
    expect(button('Check every 6 hours').disabled).toBe(false)
  })

  it('says when a job does it', async () => {
    calls.checks = async () => ({ checks: [{ id: 'updates', on: true, setting: { value: 0 }, next: null }] })
    await act(async () => root.render(<Updates key="job" />))
    await wait(0)
    expect(box.textContent).toContain('Checked by a job.')
  })
})

describe('a check that ends in the background', () => {
  const report = (packages: number) => ({ vm: 'web01', checked: 1, apt_supported: true, stacks: [{ name: 'app', outdated: 0, containers: [] }],
    summary: { packages, security: 0, reboot: false, images_outdated: 0, images_unknown: 0 } })
  /** The side bar has asked for the runs. */
  const runs = (...all: [string, string, string][]) => act(async () => {
    keep('/api/jobs', JSON.stringify(all.map(([id, action, status]) => ({ id, action, status }))), age())
    await vi.advanceTimersByTimeAsync(0)
  })
  const show = async () => {
    calls.updates = async () => ({ vms: { web01: report(2) } })
    await act(async () => root.render(<Updates key="background" />))
    await wait(0)
    loads = 0
  }

  it('brings its numbers without a reload, once', async () => {
    await runs(['old', 'updates', 'succeeded'])
    await show()
    await runs(['old', 'updates', 'succeeded'], ['b', 'updates', 'running'])
    await runs(['old', 'updates', 'succeeded'], ['b', 'updates', 'running'], ['c', 'drift', 'succeeded'])
    expect(loads).toBe(0)
    calls.updates = async () => ({ vms: { web01: report(7) } })
    for (let i = 0; i < 2; i++) await runs(['b', 'updates', 'succeeded'], ['c', 'drift', 'succeeded'])
    expect(loads).toBe(1)
    expect(box.querySelector('.page-facts')!.textContent).toContain('7 packages')
  })

  it('leaves an open dialog and an open row as they are, and says nothing when it fails', async () => {
    await runs()
    await show()
    await act(async () => { box.querySelector<HTMLButtonElement>('[aria-label="Show details for web01"]')!.click() })
    await act(async () => { button('Update…').click() })
    const boxes = () => [...document.querySelectorAll<HTMLInputElement>('[role="dialog"] input')]
    await act(async () => { boxes()[0].click(); boxes()[1].click() })
    const chosen = boxes().map((b) => b.checked)
    calls.updates = async () => ({ vms: { web01: report(7) } })
    await runs(['b', 'pipeline', 'succeeded'])
    expect(document.querySelector('[role="dialog"]')!.textContent).toContain('7 pending')
    expect(boxes().map((b) => b.checked)).toEqual(chosen)
    expect(box.querySelector('[aria-label="Hide details for web01"]')).not.toBeNull()
    calls.updates = offline
    await runs(['b', 'pipeline', 'succeeded'], ['c', 'updates', 'failed'])
    expect(box.querySelector('[role="alert"]')).toBeNull()
  })

  it('is asked for now and then by who does not see such runs, not in a hidden tab', async () => {
    who.limited = true
    await show()
    await wait(60000)
    expect(loads).toBe(1)
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    await wait(120000)
    expect(loads).toBe(1)
    hidden.mockRestore()
  })
})

describe('update check on the Updates page', () => {
  it('keeps the run and its link through a lost connection and reloads when the run has ended', async () => {
    answers = [async () => run('running'), offline, offline, async () => run('running'), async () => run('succeeded')]
    await startCheck()
    await wait(2000) // 1st answer: running
    expect(lostBadge()).toBeUndefined()
    await wait(2000) // 2nd question fails
    expect(asked).toBe(2)
    expect(link()).not.toBeNull()
    expect(lostBadge()).toBeDefined()
    expect(button('Check all for updates').disabled).toBe(true)
    expect(box.querySelector('[role="alert"]')).toBeNull()
    await wait(2000) // 3rd question fails as well: the next pause is 4 s
    expect(asked).toBe(3)
    await wait(2000)
    expect(asked).toBe(3)
    await wait(2000) // connected again, the run is still in progress
    expect(asked).toBe(4)
    expect(lostBadge()).toBeUndefined()
    expect(link()).not.toBeNull()
    const before = loads
    await wait(2000) // back to the normal pause: the run has ended
    expect(asked).toBe(5)
    expect(link()).toBeNull()
    expect(loads).toBe(before + 1)
    expect(button('Check all for updates').disabled).toBe(false)
    expect(box.querySelector('[role="alert"]')).toBeNull()
    expect(started).toBe(1)
    await wait(60000)
    expect(asked).toBe(5)
  })

  it('doubles the pause up to 30 seconds while the connection stays lost', async () => {
    answers = [offline]
    await startCheck()
    const at: number[] = []
    let seen = 0
    for (let s = 2; s <= 130; s += 2) {
      await wait(2000)
      if (asked > seen) { seen = asked; at.push(s) }
    }
    expect(at).toEqual([2, 4, 8, 16, 32, 62, 92, 122])
    expect(link()).not.toBeNull()
    expect(started).toBe(1)
  })

  it.each([['failed', 'failed'], ['cancelled', 'was cancelled']])('links to a %s run after a lost connection', async (status, words) => {
    answers = [offline, async () => run(status)]
    await startCheck()
    await wait(2000)
    expect(lostBadge()).toBeDefined()
    await wait(2000)
    const alert = box.querySelector('[role="alert"]')!
    expect(alert.textContent).toContain(`The update check ${words}.`)
    expect(alert.querySelector('a')!.getAttribute('href')).toBe('#/jobs/0a1b2c3d4e5f')
    expect(lostBadge()).toBeUndefined()
    expect(button('Check all for updates').disabled).toBe(false)
  })

  it('never asks twice at the same time', async () => {
    let open = 0
    let most = 0
    answers = [() => { open++; most = Math.max(most, open); return new Promise<Job>((res) => setTimeout(() => { open--; res(run('running')) }, 5000)) }]
    await startCheck()
    await wait(30000)
    expect(most).toBe(1)
    expect(asked).toBeGreaterThan(2)
  })

  it('stops when the run is no longer known', async () => {
    answers = [() => Promise.reject(new ApiError('job not found', 404))]
    await startCheck()
    await wait(2000)
    expect(box.querySelector('[role="alert"]')!.textContent).toContain('no longer in the list of runs')
    expect(box.querySelector('[role="alert"] a')!.getAttribute('href')).toBe('#/jobs/0a1b2c3d4e5f')
    await wait(60000)
    expect(asked).toBe(1)
  })

  it('stops asking when the page is left', async () => {
    answers = [offline]
    await startCheck()
    await wait(2000)
    expect(asked).toBe(1)
    act(() => root.unmount())
    await wait(120000)
    expect(asked).toBe(1)
    expect(vi.getTimerCount()).toBe(0)
    root = createRoot(box)
  })
})

describe('staged update of all machines', () => {
  const report = (vm: string, packages: number) => ({ vm, checked: 1, apt_supported: true, summary: { packages, security: 0, reboot: false, images_outdated: 0, images_unknown: 0 } })
  let sent: unknown[][]
  const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')
  const inDialog = (text: string) => [...dialog()!.querySelectorAll('button')].find((b) => b.textContent!.startsWith(text))!

  const open = async (reports: Record<string, unknown>) => {
    sent = []
    Object.assign(calls, {
      machines: async () => [{ name: 'app01', kind: 'vm' }, { name: 'db02', kind: 'vm' }, { name: 'web01', kind: 'vm' }, { name: 'off01', kind: 'vm' }],
      updates: async () => ({ vms: reports }),
      startJob: async (...args: unknown[]) => { sent.push(args); return run('queued') },
    })
    act(() => root.unmount())
    root = createRoot(box)
    await act(async () => root.render(<Updates />))
    await wait(0)
  }

  beforeEach(() => { window.location.hash = '' })

  it('cannot start before a machine was checked', async () => {
    await open({})
    expect(button('Update all…')).toBeUndefined()
    expect(box.textContent).toContain('No machine has been checked yet')
  })

  it('starts one run with the chosen pilot, the time limit and every other machine behind it', async () => {
    await open({ app01: report('app01', 2), web01: report('web01', 5), db02: { vm: 'db02', error: 'unreachable' }, off01: { vm: 'off01', skipped: 'not started in the spec' } })
    await act(async () => { button('Update all…').click() })
    const pilot = dialog()!.querySelector('select')!
    // only machines the last check reached can be the pilot
    expect([...pilot.options].map((o) => o.value)).toEqual(['app01', 'web01'])
    await act(async () => { pilot.value = 'web01'; pilot.dispatchEvent(new Event('change', { bubbles: true })) })
    // the machines that follow: every one that is not skipped, without the pilot
    expect([...dialog()!.querySelectorAll('.upd-staged-rest code')].map((c) => c.textContent)).toEqual(['app01', 'db02'])
    await act(async () => { inDialog('Update web01 first').click() })
    await wait(0)
    expect(sent).toEqual([['upgrade', null, { all: true, pilot: 'web01', health_timeout: 120, apt: true, docker: true, reboot: false }]])
    expect(window.location.hash).toBe('#/jobs/0a1b2c3d4e5f')
  })

  it('refuses a time limit outside 10 to 1800 seconds and shows why a run did not start', async () => {
    await open({ app01: report('app01', 2) })
    await act(async () => { button('Update all…').click() })
    const seconds = dialog()!.querySelector<HTMLInputElement>('input[type="number"]')!
    const type = (v: string) => act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(seconds, v)
      seconds.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await type('5')
    expect(inDialog('Update app01 first').disabled).toBe(true)
    await type('300')
    expect(inDialog('Update app01 first').disabled).toBe(false)
    calls.startJob = async () => { throw new ApiError('another run is in progress', 409) }
    await act(async () => { inDialog('Update app01 first').click() })
    await wait(0)
    expect(dialog()!.querySelector('[role="alert"]')!.textContent).toContain('another run is in progress')
    expect(inDialog('Update app01 first').disabled).toBe(false)
    expect(window.location.hash).toBe('')
  })
})

describe('what is to do on the Updates page', () => {
  const summary = { packages: 0, security: 0, reboot: false, images_outdated: 0, images_unknown: 0 }
  const report = (vm: string, over: object = {}, more: object = {}) => ({ vm, checked: 1, apt_supported: true, summary: { ...summary, ...over }, ...more })
  const REPORTS = {
    app01: report('app01', { packages: 3 }), web01: report('web01', { packages: 5, security: 2 }),
    db02: report('db02', { reboot: true }, { reboot_required: true, reboot_packages: ['linux-base', 'libc6'] }),
    deb01: report('deb01'), fine01: report('fine01'), lost01: { vm: 'lost01', checked: 1, error: 'unreachable', summary },
    off01: { ...report('off01', { packages: 9, reboot: true }), skipped: 'not running', skipped_at: 2 },
    pve9: report('pve9', { reboot: true }), cache1: report('cache1', { images_unknown: 1 }, { docker: true, containers: [] }),
  }
  const KERNEL = { running: '6.12.1-amd64', version: '6.12.1-1', newest: '6.12.9-1', installed: [], candidate: null, meta: ['linux-image-amd64'], reboot: true }
  const VULNS = { deb01: { vm: 'deb01', checked: 1, error: null, os: 'Debian', ecosystem: 'Debian:13', packages_scanned: 1, findings: [], images: [], kernel: KERNEL } }
  let sent: unknown[][]

  const open = async (reports: Record<string, unknown> = REPORTS, vulns: Record<string, unknown> = VULNS) => {
    sent = []
    Object.assign(calls, {
      machines: async () => Object.keys({ ...reports, new01: 1 }).map((name) => (name === 'pve9'
        ? { name, kind: 'host', address: '10.0.0.2', kernel: '6.14.8-2-pve' } : { name, kind: 'vm' })),
      updates: async () => ({ vms: reports }), vulns: async () => ({ vms: vulns }),
      hubUpdates: async () => ({ modules: [], images: [], checked_at: 1 }), nasUpdates: async () => ({ nas: [] }),
      startJob: async (...args: unknown[]) => { sent.push(args); return run('queued') },
    })
    window.location.hash = ''
    act(() => root.unmount())
    root = createRoot(box)
    await act(async () => root.render(<Updates />))
    await wait(0)
  }
  const fold = (title: string) => [...box.querySelectorAll<HTMLDetailsElement>('details.card-fold')].find((d) => d.querySelector('h2')!.textContent === title)
  const names = (at: ParentNode) => [...at.querySelectorAll('.upd-machines td.upd-name strong')].map((e) => e.textContent)
  const todo = () => names([...box.querySelectorAll('section.card')].find((c) => c.querySelector('.upd-machines'))!)
  const labelled = (label: string, at: ParentNode = box) => at.querySelector<HTMLButtonElement>(`[aria-label="${label}"]`)
  const fact = (text: string) => [...box.querySelectorAll<HTMLButtonElement>('.fact-switch')].find((b) => b.textContent!.includes(text))!
  const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')!
  const press = async (b: HTMLElement) => { await act(async () => { b.click() }); await wait(0) }
  const go = (text: string) => press([...dialog().querySelectorAll('button')].find((b) => b.querySelector('.swap-label span')?.textContent === text)!)

  it('puts the most urgent first and folds what waits for nobody, with its number', async () => {
    await open()
    expect(todo()).toEqual(['lost01', 'web01', 'db02', 'deb01', 'pve9', 'app01', 'cache1'])
    expect(names(fold('Up to date')!)).toEqual(['fine01'])
    expect(names(fold('Not checked')!)).toEqual(['new01', 'off01'])
    expect(fold('Not checked')!.textContent).toContain('2 machines')
    expect(fold('Not checked')!.textContent).toContain('Skipped: not running')
    expect(fold('Not checked')!.textContent).toContain('9 updates and a reboot pending')
    expect([fold('Up to date')!.open, fold('Not checked')!.open]).toEqual([false, false])
    expect(box.querySelectorAll('.page-head button.primary')).toHaveLength(1)
  })

  it('filters by the numbers in the head, and shows all again', async () => {
    await open()
    expect(fact('needed').textContent).toBe('3 reboots needed')  // not the machine that is off
    expect(fact('needed').getAttribute('aria-pressed')).toBe('false')
    await press(fact('needed'))
    expect(fact('needed').getAttribute('aria-pressed')).toBe('true')
    expect(todo()).toEqual(['db02', 'deb01', 'pve9'])
    expect(fold('Up to date')).toBeUndefined()
    await press(fact('security'))
    expect(todo()).toEqual(['web01'])
    await press(fact('packages'))
    expect(todo()).toEqual(['web01', 'app01'])
    await press(fact('packages'))
    expect(todo()).toHaveLength(7)
  })

  it('offers on a row only what applies to it', async () => {
    await open()
    for (const [name, reboot, update] of [['web01', false, true], ['db02', true, false], ['deb01', true, false], ['lost01', false, false], ['off01', false, false], ['fine01', false, false]] as const) {
      expect([name, !!labelled(`Reboot ${name}…`), !!labelled(`Update ${name}…`)]).toEqual([name, reboot, update])
    }
    await press(labelled('Actions for cache1')!)
    expect([...box.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent!.split(/(?<=updates|…)/)[0])).toEqual(['Check for updates', 'Update…'])
    await press(box.querySelector<HTMLElement>('[role="menuitem"]')!)
    expect(sent).toEqual([['updates', 'cache1']])
  })

  it('reboots one machine with one run that installs nothing, and says why it is needed', async () => {
    await open()
    await press(labelled('Reboot db02…')!)
    expect(dialog().textContent).toContain('Reboot db02?')
    expect(dialog().textContent).toContain('Asked for by linux-base, libc6.')
    expect(dialog().textContent).not.toContain('host')
    await go('Reboot')
    expect(sent).toEqual([['upgrade', 'db02', { apt: false, docker: false, force_reboot: true }]])
    expect(window.location.hash).toBe('#/jobs/0a1b2c3d4e5f')
  })

  it('does the same from the note about the kernel, and keeps the dialog when the run did not start', async () => {
    await open()
    const note = box.querySelector('.vul-kernel-note')!
    await press(labelled('Reboot deb01…', note)!)
    expect(dialog().textContent).toContain('Kernel 6.12.9-1 is installed, 6.12.1-1 is still running.')
    calls.startJob = async () => { throw new ApiError('another run is in progress', 409) }
    await go('Reboot')
    expect(dialog().querySelector('[role="alert"]')!.textContent).toContain('another run is in progress')
    expect(window.location.hash).toBe('')
  })

  it.each([
    ['the Proxmox host Proxer works with', 'https://10.0.0.2:8006/', 'goes down as well'],
    ['another Proxmox host', 'https://10.0.0.3:8006/', 'If Proxer itself runs on it'],
  ])('warns about %s', async (_, proxmox_endpoint, words) => {
    await open()
    calls.settings = async () => ({ proxmox_endpoint })
    await press(labelled('Reboot pve9…')!)
    const warning = dialog().querySelector('div.warn')!.textContent
    expect(warning).toContain('every VM and container on it goes down with it')
    expect(warning).toContain(words)
    expect(warning).toContain('ends as interrupted')
  })

  it('reboots several in turn, only those that need it, never a physical host', async () => {
    await open()
    await press(button('Reboot all…'))
    expect([...dialog().querySelectorAll('.upd-reboots strong')].map((e) => e.textContent)).toEqual(['db02', 'deb01'])
    expect(dialog().textContent).toContain('Not in this run: pve9.')
    const first = dialog().querySelector('select')!
    await act(async () => { first.value = 'deb01'; first.dispatchEvent(new Event('change', { bubbles: true })) })
    await go('Reboot deb01 first')
    expect(sent).toEqual([['upgrade', null, { apt: false, docker: false, machines: ['db02', 'deb01'], pilot: 'deb01', health_timeout: 120, reboot: true }]])
  })

  it('does not offer that for one machine and a host', async () => {
    await open({ db02: REPORTS.db02, pve9: REPORTS.pve9 }, {})
    expect(labelled('Reboot db02…')).not.toBeNull()
    expect(button('Reboot all…')).toBeUndefined()
  })

  it('has no buttons where the account has no right', async () => {
    who.may = ['db02']
    await open()
    expect(labelled('Reboot db02…')).not.toBeNull()
    for (const label of ['Reboot deb01…', 'Reboot pve9…', 'Update web01…', 'Actions for web01']) expect(labelled(label)).toBeNull()
    expect(button('Reboot all…')).toBeUndefined()
    expect(button('Update all…')).toBeUndefined()
    expect(box.querySelector('.vul-kernel-note button')).toBeNull()
  })

  it('folds hub and NAS below the machines while nothing is new, and opens them when something is', async () => {
    const nas = { id: 'nas', name: 'NAS', version: '25.10.1', available: null, url: null, error: null, checked: 1 }
    const again = async (over: object) => { Object.assign(calls, over); await act(async () => root.render(<Updates key={JSON.stringify(Object.keys(over)) + Math.random()} />)); await wait(0) }
    await open()
    await again({ nasUpdates: async () => ({ nas: [nas] }) })
    expect(fold('Hub')!.parentElement!.id).toBe('hub-updates')
    expect(fold('Hub')!.open || fold('NAS')!.open).toBe(false)
    const table = box.querySelector('.upd-machines')!
    expect(table.compareDocumentPosition(box.querySelector('#hub-updates')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    await again({ nasUpdates: async () => ({ nas: [{ ...nas, error: 'no answer' }] }), hubUpdates: offline })
    expect([fold('Hub'), fold('NAS')]).toEqual([undefined, undefined])
    expect(box.querySelector('#hub-updates')!.textContent).toContain('could not be read')
    await again({ nasUpdates: async () => ({ nas: [{ ...nas, available: '25.10.2' }] }),
      hubUpdates: async () => ({ modules: [{ id: 'nginx', name: 'nginx', installed: '1.0.0', latest: '1.1.0', state: 'hub' }], images: [], checked_at: 1 }) })
    expect([fold('Hub'), fold('NAS')]).toEqual([undefined, undefined])
    expect(box.querySelector('#hub-updates')!.textContent).toContain('1.1.0')
  })

  it('says so when nothing is pending', async () => {
    await open({ fine01: REPORTS.fine01 }, {})
    expect(box.textContent).toContain('Nothing is pending on 1 checked machine.')
    expect(box.querySelector('.page-facts')!.textContent).toContain('nothing pending')
  })
})

describe('updates of the NAS', () => {
  const nas = { id: 'nas', name: 'NAS', version: 'TrueNAS-25.10.1', available: '25.10.2', url: 'https://example.org/notes', error: null, checked: 1_800_000_000 }

  it('shows them, asks again on demand, and has nothing to install them', async () => {
    const fresh: unknown[] = []
    calls.nasUpdates = async (f) => { fresh.push(f); return { nas: [nas] } }
    await act(async () => root.render(<NasUpdatesCard />))
    expect(box.textContent).toContain('25.10.1')
    expect(box.textContent).toContain('25.10.2')
    expect([...box.querySelectorAll('button')].map((b) => b.textContent)).toEqual(['Check the NAS'])
    await act(async () => { button('Check the NAS').click() })
    expect(fresh).toEqual([false, true])
  })

  it('is on the start page only when there is one', () => {
    const base = { live: null, vms: [], hosts: [], jobs: [], updates: {}, drift: null, certificates: [], schedules: [], services: [], broken: {} }
    expect(attention({ ...base, nas: [{ ...nas, available: null }] }, 0)).toEqual([])
    expect(attention({ ...base, nas: [nas] }, 0).map((i) => [i.key, i.href])).toEqual([['nas-update', '#/updates']])
  })
})

describe('the sums beside the title of the Updates page', () => {
  const reload = async (report: object) => {
    const summary = { packages: 0, security: 0, reboot: false, images_outdated: 0, images_unknown: 0 }
    Object.assign(calls, { updates: async () => ({ vms: { web01: { vm: 'web01', checked: 1, summary, ...report } } }) })
    await act(async () => root.render(<Updates key="again" />))
    await wait(0)
    return box.querySelector('.page-facts')!.textContent
  }
  it('says that nothing is pending after a complete check', async () => {
    expect(await reload({})).toContain('nothing pending')
  })
  it.each([
    ['the package list', { apt_error: 'apt-get update failed' }],
    ['Docker', { docker: true, docker_error: 'permission denied' }],
    ['a registry', { docker: true, summary: { packages: 0, security: 0, reboot: false, images_outdated: 0, images_unknown: 1 } }],
  ])('does not say so when %s could not be read', async (_, report) => {
    const facts = await reload(report)
    expect(facts).toContain('1 checked only in part')
    expect(facts).not.toContain('nothing pending')
  })
})
