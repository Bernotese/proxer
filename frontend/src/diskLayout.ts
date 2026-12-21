import type { DataDisk, Partition, Volume } from './types'

/** What the API accepts (models.py: MAX_DATA_DISKS, MAX_PARTITIONS, DATA_DISK_SLOT, SYSTEM_MOUNTS). */
export const MAX_DATA_DISKS = 8
export const MAX_PARTITIONS = 8
export const DATA_DISK_SLOT = 10
const SYSTEM_MOUNTS = ['/boot', '/dev', '/proc', '/sys', '/run', '/etc', '/usr', '/bin', '/sbin', '/lib', '/lib64', '/root']
const MOUNT_OK = /^(\/[A-Za-z0-9._+-]+)+$/
const OPTIONS_OK = /^[A-Za-z0-9_.=:+-]+(,[A-Za-z0-9_.=:+-]+)*$/
const LABEL_OK = /^[A-Za-z0-9_.-]{1,12}$/

/** Mount points people ask for most, offered while typing. */
export const COMMON_MOUNTS = ['/var/lib/docker', '/var/log', '/var', '/home', '/srv', '/data', '/opt', '/tmp']

/** The Proxmox slot of the n-th data disk (0-based): scsi10, scsi11, … */
export const diskSlot = (index: number) => `scsi${DATA_DISK_SLOT + index}`
export const emptyPartition = (): Partition => ({ mount: '', fs: 'ext4', size_gb: null, options: 'defaults', label: null })
export const emptyDisk = (): DataDisk => ({ size_gb: 20, storage: null, partitions: [{ ...emptyPartition(), mount: '/data' }] })

const clean = (mount: string | null | undefined) => {
  const m = (mount ?? '').trim()
  return m.length > 1 ? m.replace(/\/+$/, '') : m
}

/** Why one partition cannot be saved (null = fine). The API checks the same again. */
export function partitionError(p: Partition): string | null {
  const mount = clean(p.mount)
  if (p.fs === 'swap') {
    if (mount) return 'swap has no mount point'
  } else {
    if (!mount) return 'needs a mount point'
    if (mount === '/') return '/ is the boot disk'
    if (!MOUNT_OK.test(mount) || mount.split('/').some((x) => x === '.' || x === '..')) return 'the mount point is an absolute path, e.g. /var/lib/docker'
    if (SYSTEM_MOUNTS.some((s) => mount === s || mount.startsWith(`${s}/`))) return `${mount} belongs to the system`
  }
  if (p.size_gb != null && (!Number.isInteger(p.size_gb) || p.size_gb < 1)) return 'the size is a whole number of GB'
  if (p.options && p.options !== 'defaults' && !OPTIONS_OK.test(p.options.trim())) return 'mount options as in fstab, e.g. defaults,noatime'
  if (p.label && !LABEL_OK.test(p.label.trim())) return 'a label has up to 12 letters, digits and . _ -'
  return null
}

/** Every reason a layout cannot be saved, each named by disk (and partition). Empty = fine. */
export function layoutErrors(disks: DataDisk[]): string[] {
  const out: string[] = []
  const seen = new Map<string, number>()
  if (disks.length > MAX_DATA_DISKS) out.push(`at most ${MAX_DATA_DISKS} data disks`)
  disks.forEach((d, i) => {
    const disk = `Disk ${i + 1}`
    if (!Number.isInteger(d.size_gb) || d.size_gb < 1) out.push(`${disk}: the size is a whole number of GB`)
    if (d.partitions.length > MAX_PARTITIONS) out.push(`${disk}: at most ${MAX_PARTITIONS} partitions`)
    d.partitions.forEach((p, j) => {
      const e = partitionError(p)
      if (e) out.push(`${disk}, partition ${j + 1}: ${e}`)
      if (p.size_gb == null && j !== d.partitions.length - 1) out.push(`${disk}, partition ${j + 1}: only the last partition can take the rest of the disk`)
      const mount = p.fs === 'swap' ? '' : clean(p.mount)
      if (mount && seen.has(mount)) out.push(`${disk}, partition ${j + 1}: ${mount} is used already (disk ${seen.get(mount)! + 1})`)
      else if (mount) seen.set(mount, i)
    })
    const fixed = d.partitions.reduce((n, p) => n + (p.size_gb ?? 0), 0)
    const rest = d.partitions.length > 0 && d.partitions[d.partitions.length - 1].size_gb == null
    if (fixed > d.size_gb || (rest && fixed >= d.size_gb)) out.push(`${disk}: the partitions need ${fixed} GB${rest ? ' plus the rest' : ''}, the disk has ${d.size_gb} GB`)
  })
  return out
}

/** GB a disk has left after its partitions with a size (what "the rest" gets, or what is unused). */
export const freeGb = (d: DataDisk) => d.size_gb - d.partitions.reduce((n, p) => n + (p.size_gb ?? 0), 0)

/** One line per disk for summaries: "50 GB: /var/lib/docker (ext4)". */
export const describeDisk = (d: DataDisk) =>
  `${d.size_gb} GB${d.partitions.length ? `: ${d.partitions.map((p) => (p.fs === 'swap' ? 'swap' : `${clean(p.mount) || '?'} (${p.fs})`)).join(', ')}` : ', not partitioned'}`

/** What the API accepts (models.py: MAX_VOLUMES). */
export const MAX_VOLUMES = 16
export const describeVolume = (v: Volume) => `${v.size_gb || '?'} GB at ${v.mount || '(no mount point yet)'}`

/** Every reason the volumes of a container cannot be saved. Empty = fine. */
export function volumeErrors(volumes: Volume[]): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  volumes.forEach((v, i) => {
    const e = partitionError({ mount: v.mount, fs: 'ext4', size_gb: null, options: 'defaults', label: null })
    if (e) out.push(`Volume ${i + 1}: ${e === '/ is the boot disk' ? '/ is the root disk' : e}`)
    if (!Number.isInteger(v.size_gb) || v.size_gb < 1) out.push(`Volume ${i + 1}: the size is a whole number of GB`)
    const mount = clean(v.mount)
    if (mount && seen.has(mount)) out.push(`Volume ${i + 1}: ${mount} is used already`)
    seen.add(mount)
  })
  return out
}
