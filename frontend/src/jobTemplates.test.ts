import { expect, it } from 'vitest'
import { ACTION_GROUPS } from './jobActions'
import { JOB_TEMPLATES, jobFrom, openPoints, type Known } from './jobTemplates'
import type { Feature, IntegrationOut, JobDefOut, MachineRef, Settings } from './types'

const template = (main: string) => JOB_TEMPLATES.find((t) => t.main === main)!
const machine = (name: string, modules: string[] = []): MachineRef => ({ kind: 'vm', name, tags: [], address: null, modules })
const proxy = (enabled = true) => ({ id: 'npm', enabled, capabilities: ['proxy'] }) as unknown as IntegrationOut
const settings = (events: string[] | null, updates_interval_hours = 0) =>
  ({ updates_interval_hours, notifications: events ? [{ name: 'phone', type: 'discord', secret: 'x', events }] : [] }) as unknown as Settings
const texts = (main: string, known: Known, job = jobFrom(template(main), known)) => openPoints(template(main), job, known).map((p) => p.text)

it('names every action once, with one line', () => {
  const all = ACTION_GROUPS.flatMap((g) => g.actions)
  expect(new Set(all.map((a) => a.id)).size).toBe(all.length)
  for (const a of all) expect(a.line.length, a.id).toBeLessThanOrEqual(60)
})

it('takes a free id', () => {
  const jobs = ['disk-space', 'disk-space-2'].map((id) => ({ job: { ...jobFrom(template('space-check')), id } }) as JobDefOut)
  expect(jobFrom(template('space-check'), { jobs }).id).toBe('disk-space-3')
  expect(jobFrom(template('space-check')).id).toBe('disk-space')
})

it('rolls a certificate out where it is used', () => {
  const machines = [machine('web01', ['nginx', 'ssl']), machine('web02', ['ssl@shop']), machine('db01', ['mysql'])]
  const steps = (known: Known) => jobFrom(template('certificate'), known).stages[1].steps
  expect(steps({ machines, connections: [proxy()] }).map((s) => s.action)).toEqual(['configure', 'proxy-apply'])
  expect(steps({ machines, connections: [proxy(false)] }).map((s) => s.action)).toEqual(['configure'])
  expect(steps({ machines }).map((s) => s.action)).toEqual(['configure'])  // the connections could not be read
  expect(steps({ machines })[0].hosts).toEqual({ all: false, names: ['web01', 'web02'], tags: [], exclude: [] })
  const nobody: Known = { machines: [machine('db01')], certificates: [] }
  const points = openPoints(template('certificate'), jobFrom(template('certificate'), nobody), nobody)
  expect(points.filter((p) => p.must).map((p) => p.text)).toEqual([expect.stringContaining('no machine has the module ssl')])
  expect(points.map((p) => p.text)).toContain('There is no certificate yet that renews automatically.')
})

it('asks for the pilot, or goes without on request', () => {
  const t = template('upgrade'), job = jobFrom(t)
  const [p] = openPoints(t, job, {})
  expect(p.must).toBe(true)
  const without = p.instead!.job
  expect(without.stages[1].steps[0].options).toEqual({ apt: true, docker: true, prune: true, reboot: false })
  expect(openPoints(t, without, {})).toEqual([])
  expect(job.stages[1].steps[0].options.pilot).toBe('')
  expect(template('upgrade').job.stages[1].steps[0].options!.pilot).toBe('')
})

it('says who hears of it', () => {
  expect(texts('updates', { settings: settings(null) })).toEqual(['Nobody gets a message yet: there is no notification channel.'])
  expect(texts('updates', { settings: settings(['run_failed']) })).toEqual([expect.stringContaining('tick the event New updates')])
  expect(texts('updates', { settings: settings(['updates']) })).toEqual([])
  expect(texts('updates', { settings: settings(['updates'], 24) })).toEqual([expect.stringContaining('every 24 hours')])
  const known = { settings: settings(['updates']) }, job = jobFrom(template('space-check'))
  expect(texts('space-check', known, job)).toEqual([expect.stringContaining('Pick one below')])
  expect(texts('space-check', known, { ...job, notify: { channels: [{ channel: 'phone', on: ['failure'] }] } })).toEqual([])
  expect(texts('space-check', known, { ...job, notify: { channels: [{ channel: 'phone', on: ['success'] }] } })).toHaveLength(1)
})

it('names what a step needs, and a job that does the same', () => {
  const missing = (id: string, text: string) => ({ id, needs: [{ text, state: 'missing', required: true, detail: '', href: '#/backups', action: 'Open Backups' }] }) as unknown as Feature
  const features = [missing('app_updates', 'A backup server'), missing('restore_tests', 'The test network')]
  const job = jobFrom(template('vm-backup'))
  expect(texts('vm-backup', { features }, job)).toEqual([expect.stringContaining('A backup server'), expect.stringContaining('The test network')])
  job.stages[0].steps[0].options = { storage: 'nas' }  // a step can name its storage
  expect(texts('vm-backup', { features }, job)).toEqual([expect.stringContaining('The test network')])
  const jobs = [{ job: { ...job, name: 'Back up all machines' } } as JobDefOut]
  expect(texts('vm-backup', { jobs })).toEqual(['The job Back up all machines already has the step Machine backup on a schedule.'])
  expect(texts('vm-backup', { machines: [machine('web01')] })).toEqual([expect.stringContaining('succeeds without a backup')])
  expect(texts('vm-backup', { machines: [{ ...machine('web01'), on_proxmox: true }] })).toEqual([])
  expect(texts('vm-backup', { machines: [] })).toEqual([expect.stringContaining('no machine yet')])
})
