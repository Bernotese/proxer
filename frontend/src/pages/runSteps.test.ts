import { describe, expect, it } from 'vitest'
import type { JobEvent, PipelineState } from '../types'
import { failures } from './runFailures'
import { machineResults, runSteps, silentSteps } from './runSteps'

const ev = (type: string, data: Record<string, unknown>): JobEvent => ({ type, t: 1, ...data })
const at = (stage: number, step: number, host: string | null) => ({ ctx: { stage, step, host } })
const step = (action: string, name: string, host_status: Record<string, string>, status = 'succeeded') =>
  ({ name, action, continue_on_error: false, status, host_status })
const result = (events: JobEvent[], pipeline: PipelineState | null, machines: string[] | null, silent = false) => {
  const steps = runSteps(events, false)
  return machineResults([...steps, ...silentSteps(steps, events, pipeline)], failures(events, pipeline), machines, false, silent).map((r) => [r.name, r.status, r.text])
}

describe('the result of a run per machine', () => {
  it('knows what every step of a job did on its own machines', () => {
    const pipeline = { stages: [
      { name: 'before', status: 'succeeded', steps: [
        step('space-check', 'Disk space', { db01: 'succeeded', dns01: 'succeeded', web01: 'succeeded', lab01: 'skipped' }),
        step('vm-backup', 'Backup', { db01: 'succeeded', web01: 'succeeded' }),
      ] },
      { name: 'upgrade', status: 'failed', steps: [
        step('upgrade', 'Upgrade packages', { db01: 'succeeded', web01: 'failed' }, 'failed'),
        step('power', 'Restart', { nas01: 'pending' }, 'skipped'),
      ] },
    ] } as unknown as PipelineState
    const events = [
      ...['db01', 'dns01', 'web01'].map((vm) => ev('space', { vm, disk: '/', percent: 41, status: 'ok', ...at(0, 0, vm) })),
      ev('step_host', { stage: 0, step: 0, host: 'lab01', status: 'skipped', note: 'not started in the spec' }),
      ...['db01', 'web01'].map((vm) => ev('vm-backup', { vm, status: 'succeeded', ...at(0, 1, vm) })),
      ev('upgrade', { vm: 'db01', part: 'apt', status: 'changed', ...at(1, 0, 'db01') }),
      ev('upgrade', { vm: 'web01', part: 'apt', status: 'failed', error: 'dpkg is locked', ...at(1, 0, 'web01') }),
    ]
    expect(result(events, pipeline, ['db01', 'dns01', 'lab01', 'nas01', 'web01'])).toEqual([
      ['db01', 'changed', '1 changed, disk space, backup'],
      ['dns01', 'changed', 'disk space'],
      ['lab01', 'skipped', 'not started in the spec'],
      ['nas01', 'open', 'nothing recorded for it'],  // the job stopped before it
      ['web01', 'failed', 'disk space, backup'],
    ])
  })

  it('takes the word of the job for a step without an event of its own, and only for that', () => {
    const pipeline = { stages: [{ name: 'on', status: 'succeeded', steps: [
      step('power', 'Switch on', { db01: 'succeeded', web01: 'succeeded' }), step('vm-backup', '', { web01: 'succeeded' }),
    ] }] } as unknown as PipelineState
    expect(result([ev('vm-backup', { vm: 'web01', status: 'succeeded', ...at(0, 1, 'web01') })], pipeline, null)).toEqual([
      ['web01', 'changed', 'backup, Switch on'], ['db01', 'changed', 'Switch on'],
    ])
  })

  it('shows checks started by hand: updates, vulnerabilities and disks', () => {
    expect(result([
      ev('updates', { vm: 'db01', status: 'checked' }), ev('vulns', { vm: 'db01', status: 'checked', summary: {} }),
      ev('updates', { vm: 'dns01', status: 'skipped', note: 'switched off' }),
      ev('updates', { vm: 'web01', status: 'failed', error: 'no route to host' }),
      ev('space', { vm: 'nas01', disk: '/', percent: 97, status: 'full' }), ev('space', { vm: null, disk: 'local', percent: 20, status: 'ok' }),
    ], null, null)).toEqual([
      ['db01', 'changed', 'update check, vulnerability scan'], ['dns01', 'skipped', 'switched off'], ['web01', 'failed', ''],
      ['nas01', 'failed', ''], ['Proxmox storages', 'changed', 'disk space'],
    ])
  })

  it('says of a staged update which machines it left as they were', () => {
    expect(result([
      ev('rollout_host', { vm: 'db01', role: 'pilot', status: 'running' }), ev('rollout_host', { vm: 'db01', role: 'pilot', status: 'failed', problems: ['port 5432'] }),
      ev('rollout', { status: 'paused', pilot: 'db01', failed: 'db01', problems: ['port 5432'], untouched: ['web01'] }),
      ev('rollout_host', { vm: 'web01', role: 'group', status: 'untouched' }),
    ], null, null)).toEqual([['db01', 'failed', ''], ['web01', 'skipped', 'not updated: the staged update stopped before it']])
  })

  it('does not call a machine unreached that a good run said nothing about', () => {
    expect(result([], null, ['db01'], true)).toEqual([['db01', 'changed', '']])
    expect(result([], null, ['db01'])).toEqual([['db01', 'open', 'nothing recorded for it']])
  })
})
