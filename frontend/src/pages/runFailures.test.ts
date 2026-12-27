import { describe, expect, it } from 'vitest'
import type { JobEvent, PipelineState } from '../types'
import { failures, lastWord } from './runFailures'

const ev = (type: string, data: Record<string, unknown>): JobEvent => ({ type, t: 1, ...data })

describe('what failed in a run', () => {
  it('reads the reason from the event of each kind of work, and nothing from what went well', () => {
    const rows = failures([
      ev('vm-backup', { vm: 'web01', status: 'succeeded', seconds: 4 }),
      ev('vm-backup', { vm: 'db01', status: 'failed', error: 'storage pbs is not reachable' }),
      ev('upgrade', { vm: 'web01', part: 'apt', status: 'failed', error: 'E: dpkg was interrupted' }),
      ev('upgrade', { vm: 'web01', part: 'stack', stack: 'shop', status: 'failed', error: 'pull failed' }),
      ev('space', { vm: 'nas01', disk: '/', percent: 97, status: 'full' }),
      ev('space', { vm: null, disk: null, status: 'error', error: 'Proxmox did not answer' }),
      ev('certificate', { id: 'wild', status: 'failed', error: 'the TXT record did not appear' }),
      ev('restore-test', { vm: 'db01', test: 't1', status: 'failed', note: 'the service postgresql did not start' }),
      ev('dns', { integration: 'pihole', mode: 'apply', ok: false, error: 'HTTP 401' }),
      ev('dns', { integration: 'adguard', mode: 'apply', ok: true, error: null }),
      ev('task', { vm: 'web01', module: 'nginx', step: 'config test', status: 'failed', detail: 'nginx -t failed:\nline 1\nunknown directive "sever"' }),
      ev('task', { vm: 'web01', module: 'nginx', step: 'package', status: 'changed', detail: '' }),
      ev('host', { vm: 'pi', status: 'unreachable', error: 'Connection timed out' }),
    ], null)
    expect(rows.map((r) => [r.where, r.what, r.why])).toEqual([
      ['db01', 'backup', 'storage pbs is not reachable'],
      ['web01', 'upgrade · apt', 'E: dpkg was interrupted'],
      ['web01', 'upgrade · stack shop', 'pull failed'],
      ['nas01', 'disk /', '97% used, over the limit'],
      ['Proxmox storages', 'space check', 'Proxmox did not answer'],
      ['wild', 'certificate', 'the TXT record did not appear'],
      ['db01', 'restore test', 'the service postgresql did not start'],
      ['pihole', 'DNS · apply', 'HTTP 401'],
      ['web01', 'nginx · config test', 'nginx -t failed: unknown directive "sever"'],
      ['pi', 'not reachable over SSH', 'Connection timed out'],
    ])
  })

  it('names the step of a job and where its log is, and lists a failed step that gave no reason', () => {
    const pipeline = { name: 'nightly', stages: [{ name: 'main', status: 'failed', steps: [
      { name: 'Back up', action: 'vm-backup', hosts: ['db01'], skipped_hosts: [], modules: null, continue_on_error: true, status: 'failed', host_status: { db01: 'failed', web01: 'succeeded' } },
      { name: '', action: 'configure', hosts: ['web01'], skipped_hosts: [], modules: null, continue_on_error: false, status: 'failed', host_status: { web01: 'failed' } },
      { name: 'Call the hook', action: 'http', hosts: [], skipped_hosts: [], modules: null, continue_on_error: false, status: 'failed', host_status: {} },
    ] }] } as unknown as PipelineState
    const rows = failures([
      ev('vm-backup', { vm: 'db01', status: 'failed', error: 'no space left', ctx: { stage: 0, step: 0, host: 'db01' } }),
      ev('step_host', { stage: 0, step: 1, host: 'web01', status: 'failed', note: 'the Proxmox part failed' }),
    ], pipeline)
    expect(rows).toEqual([
      { where: 'web01', what: 'Software only', why: 'the Proxmox part failed', at: { stage: 0, step: 1, host: null } },
      { where: '', what: 'Call the hook', why: '', at: { stage: 0, step: 2, host: null } },
      // the step may fail: it did not stop the run, so it comes last and is marked
      { where: 'db01', what: 'Back up: backup', why: 'no space left', at: { stage: 0, step: 0, host: 'db01' }, allowed: true },
    ])
  })

  it('reads a machine Proxmox refused from its change event, not one that was only skipped', () => {
    expect(failures([
      ev('change', { vm: 'web01', kind: 'update', spec_field: 'memory_mb', status: 'failed', note: 'the node has 8 GiB' }),
      ev('change', { vm: 'db01', kind: 'update', spec_field: 'cores', status: 'skipped', note: 'not its turn' }),
    ], null)).toEqual([{ where: 'web01', what: 'on Proxmox · update · memory_mb', why: 'the node has 8 GiB' }])
  })

  it('says the same failure once', () => {
    const e = ev('vm', { vm: 'web01', status: 'failed', error: 'storage full' })
    expect(failures([e, e], null)).toHaveLength(1)
  })

  it('takes the last word of the run from the end of the log only', () => {
    expect(lastWord(['✘ web01: early', 'a', 'b', 'c', 'd', 'e', 'f'])).toBe('')
    expect(lastWord(['working', '✘ 2 of 3 backups failed', '! notification failed: Timeout'])).toBe('2 of 3 backups failed')
    expect(lastWord(['✘ web01: no space left', '✘ vm-backup finished with errors'])).toBe('')
  })
})
