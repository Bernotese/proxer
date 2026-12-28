import { describe, expect, it } from 'vitest'
import type { Change } from '../types'
import { destroyConfirms, destroyLines, NOT_READ, replaceConfirms, replaceLines } from './replaceConfirm'

const change = (over: Partial<Change>): Change => ({
  vm: 'web01', kind: 'replace', field: 'image', spec_field: 'image', current: 'ubuntu-24.04', desired: 'debian-13',
  note: '', destructive: true, vmid: 100, ...over,
})

describe('replaceConfirms', () => {
  it('passes every replace change with its VM ID, values and lost disks', () => {
    const disks = ['scsi0: 20 GB on local-lvm', 'scsi10: 50 GB on local-lvm']
    const plan = [
      change({ loses: disks }),
      change({ field: 'storage', spec_field: 'disk.storage', current: 'local-lvm', desired: 'fast', loses: disks }),
      change({ vm: 'db01', vmid: 101, field: 'node', current: 'pve', desired: 'pve2', loses: ['scsi0: 20 GB on local-lvm'] }),
      change({ vm: 'web02', vmid: 102, kind: 'update', field: 'cores', current: 2, desired: 4 }),
      change({ vm: 'old', vmid: 130, kind: 'destroy', field: null }),
    ]
    expect(replaceConfirms(plan)).toEqual([
      { vmid: 100, changes: [
        { field: 'image', current: 'ubuntu-24.04', desired: 'debian-13', loses: disks },
        { field: 'storage', current: 'local-lvm', desired: 'fast', loses: disks },
      ] },
      { vmid: 101, changes: [{ field: 'node', current: 'pve', desired: 'pve2', loses: ['scsi0: 20 GB on local-lvm'] }] },
    ])
  })

  it('is empty for a plan without replacements', () => {
    expect(replaceConfirms([change({ kind: 'update' }), change({ kind: 'error' })])).toEqual([])
  })
})

describe('replaceLines', () => {
  it('names the reason and, once per VM, the disks that are deleted', () => {
    const disks = ['scsi0: 20 GB on local-lvm', 'scsi10: 50 GB on local-lvm']
    const backup = { state: 'stale' as const, time: 1, storage: 'pbs', volid: 'pbs:backup/vm/100/1', text: '2026-12-01 03:00 UTC on pbs (19 days old, older than 24 h)' }
    const lines = replaceLines([
      change({ loses: disks, backup }),
      change({ field: 'storage', spec_field: 'disk.storage', current: 'local-lvm', desired: 'fast', loses: disks, backup }),
    ])
    expect(lines).toEqual([
      '• web01 (#100): image ubuntu-24.04 → debian-13',
      '   deleted with it: scsi0: 20 GB on local-lvm, scsi10: 50 GB on local-lvm',
      '   last backup: 2026-12-01 03:00 UTC on pbs (19 days old, older than 24 h)',
      '• web01 (#100): disk.storage local-lvm → fast',
    ])
  })

  it('says that the disks were not read instead of naming none, and confirms no disks then', () => {
    const gone = [{ ...change({}), kind: 'destroy' as const, vm: 'old', vmid: 7, loses: null }, { ...change({}), kind: 'destroy' as const, vm: 'older', vmid: 8, loses: [] }]
    expect(destroyLines(gone)).toEqual(['• old (#7)', `   ${NOT_READ}`, '• older (#8)'])
    expect(destroyConfirms(gone)).toEqual([{ vmid: 8, loses: [] }])
  })
})
