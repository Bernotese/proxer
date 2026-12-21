import type { ContainerOptions, VM } from '../types'

/** The four areas of a machine: the steps of a new one, free tabs of an existing one. */
export type Step = 'basics' | 'network' | 'modules' | 'review'
export const STEPS: [Step, string][] = [['basics', 'Basics'], ['network', 'Network & access'], ['modules', 'Modules'], ['review', 'Review & roll out']]

/** What the API accepts as a machine name (models.py: NAME_RE). */
export const NAME_OK = /^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$/

export interface Size { id: string; label: string; cores: number; memory_mb: number; disk_gb: number }
/** Sizes to pick instead of setting cores, memory and disk one by one. */
export const SIZES: Size[] = [
  { id: 'small', label: 'Small', cores: 2, memory_mb: 2048, disk_gb: 32 },
  { id: 'medium', label: 'Medium', cores: 4, memory_mb: 4096, disk_gb: 64 },
  { id: 'large', label: 'Large', cores: 8, memory_mb: 16384, disk_gb: 128 },
]
/** A container brings no kernel and no installed system of its own, so it starts smaller. */
export const CONTAINER_SIZES: Size[] = [
  { id: 'small', label: 'Small', cores: 1, memory_mb: 512, disk_gb: 8 },
  { id: 'medium', label: 'Medium', cores: 2, memory_mb: 2048, disk_gb: 16 },
  { id: 'large', label: 'Large', cores: 4, memory_mb: 4096, disk_gb: 32 },
]
export const isContainer = (vm: Pick<VM, 'type'>) => vm.type === 'container'
export const sizesFor = (vm: Pick<VM, 'type'>) => (isContainer(vm) ? CONTAINER_SIZES : SIZES)
/** What Proxmox calls the machine, for texts. */
export const nounOf = (vm: Pick<VM, 'type'>) => (isContainer(vm) ? 'container' : 'VM')
export const emptyContainer = (): ContainerOptions => ({ swap_mb: 512, nesting: true, volumes: [] })
/** The preset a machine's hardware matches, if any. */
export const sizeOf = (vm: Pick<VM, 'type' | 'cores' | 'memory_mb' | 'disk'>) =>
  sizesFor(vm).find((z) => z.cores === vm.cores && z.memory_mb === vm.memory_mb && z.disk_gb === vm.disk.size_gb)
export const gb = (mb: number) => `${(mb / 1024).toFixed(mb % 1024 ? 1 : 0)} GB`
