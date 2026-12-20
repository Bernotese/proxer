import { describe, expect, it } from 'vitest'
import { describeDisk, diskSlot, emptyDisk, emptyPartition, freeGb, layoutErrors, partitionError } from './diskLayout'
import type { DataDisk, Partition } from './types'

const part = (p: Partial<Partition>): Partition => ({ ...emptyPartition(), ...p })
const disk = (size_gb: number, ...partitions: Partial<Partition>[]): DataDisk => ({ size_gb, storage: null, partitions: partitions.map(part) })

describe('disk layout', () => {
  it('names the Proxmox slots from scsi10 on', () => {
    expect([0, 1, 7].map(diskSlot)).toEqual(['scsi10', 'scsi11', 'scsi17'])
  })

  it('starts a new disk with something that can be saved', () => {
    expect(layoutErrors([emptyDisk()])).toEqual([])
  })

  it.each<[Partial<Partition>, string | null]>([
    [{ mount: '/var/lib/docker' }, null],
    [{ mount: '/data/', size_gb: 5, options: 'defaults,noatime', label: 'data' }, null],
    [{ fs: 'swap', size_gb: 2 }, null],
    [{ mount: '' }, 'needs a mount point'],
    [{ mount: '/' }, '/ is the boot disk'],
    [{ mount: 'data' }, 'the mount point is an absolute path, e.g. /var/lib/docker'],
    [{ mount: '/a/../b' }, 'the mount point is an absolute path, e.g. /var/lib/docker'],
    [{ mount: '/etc/app' }, '/etc/app belongs to the system'],
    [{ mount: '/usr' }, '/usr belongs to the system'],
    [{ mount: '/swap', fs: 'swap' }, 'swap has no mount point'],
    [{ mount: '/data', size_gb: 0 }, 'the size is a whole number of GB'],
    [{ mount: '/data', options: 'a b' }, 'mount options as in fstab, e.g. defaults,noatime'],
    [{ mount: '/data', label: 'far-too-long-label' }, 'a label has up to 12 letters, digits and . _ -'],
  ])('partition %j: %s', (p, want) => expect(partitionError(part(p))).toBe(want))

  it('checks sizes per disk', () => {
    expect(layoutErrors([disk(10, { mount: '/a', size_gb: 6 }, { mount: '/b', size_gb: 6 })])).toEqual(['Disk 1: the partitions need 12 GB, the disk has 10 GB'])
    expect(layoutErrors([disk(10, { mount: '/a', size_gb: 10 }, { mount: '/b' })])).toEqual(['Disk 1: the partitions need 10 GB plus the rest, the disk has 10 GB'])
    expect(layoutErrors([disk(10, { mount: '/a', size_gb: 10 })])).toEqual([])
    expect(layoutErrors([disk(10, { mount: '/a' }, { mount: '/b', size_gb: 2 })])).toEqual(['Disk 1, partition 1: only the last partition can take the rest of the disk'])
    expect(layoutErrors([disk(0)])).toEqual(['Disk 1: the size is a whole number of GB'])
  })

  it('finds a mount point used twice, across disks too', () => {
    expect(layoutErrors([disk(10, { mount: '/data' }), disk(10, { mount: '/data/' })])).toEqual(['Disk 2, partition 1: /data is used already (disk 1)'])
    expect(layoutErrors([disk(10, { fs: 'swap', size_gb: 1 }, { fs: 'swap', size_gb: 1 })])).toEqual([])
    expect(layoutErrors(Array.from({ length: 9 }, () => disk(1)))).toEqual(['at most 8 data disks'])
  })

  it('describes a disk in one line', () => {
    expect(describeDisk(disk(50, { mount: '/var/lib/docker' }))).toBe('50 GB: /var/lib/docker (ext4)')
    expect(describeDisk(disk(20, { mount: '/var/log', size_gb: 10 }, { fs: 'swap', size_gb: 2 }, { mount: '/data', fs: 'xfs' }))).toBe('20 GB: /var/log (ext4), swap, /data (xfs)')
    expect(describeDisk(disk(5))).toBe('5 GB, not partitioned')
    expect(freeGb(disk(20, { mount: '/a', size_gb: 5 }, { mount: '/b' }))).toBe(15)
  })
})
