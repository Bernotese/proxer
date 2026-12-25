import type { ContainerOptions, Image, Settings, VM } from '../types'

/** The four areas of a machine: the steps of a new one, free tabs of an existing one. */
export type Step = 'basics' | 'network' | 'modules' | 'review'
export const STEPS: [Step, string][] = [['basics', 'Basics'], ['network', 'Network & access'], ['modules', 'Modules'], ['review', 'Review & roll out']]

/** Whether nothing inside the machine is configured. Its image decides; without one (imported, unknown) the machine says so. */
export const isAppliance = (vm: VM, images: Image[]) =>
  !isContainer(vm) && !!((vm.imported ? undefined : images.find((i) => i.id === vm.image)) ?? vm).appliance
/** An appliance has no modules to pick. */
export const stepsFor = (appliance: boolean) => (appliance ? STEPS.filter(([id]) => id !== 'modules') : STEPS)

/** The machine with this image. A new one takes the image's defaults (CPU, memory, disk, modules); an existing one keeps
 * its own. What an appliance cannot have is taken out; the next image gives it back, from the machine as it was `before`
 * the appliance was picked. */
export function withImage(vm: VM, id: string, images: Image[], settings: Settings, isNew: boolean, before?: VM | null): VM {
  const from = images.find((i) => i.id === id)
  const d = isNew ? from?.vm_defaults : undefined
  const next: VM = {
    ...vm, image: id, cores: d?.cores || vm.cores, memory_mb: d?.memory_mb || vm.memory_mb,
    disk: d?.disk_gb ? { ...vm.disk, size_gb: d.disk_gb } : vm.disk,
    modules: [...vm.modules, ...(d?.modules ?? []).filter((m) => !vm.modules.some((x) => x.id === m)).map((m) => ({ id: m, inputs: {} }))],
  }
  if (from?.appliance) return { ...next, disks: [], modules: [], networks: vm.networks.map((n) => ({ ...n, mode: 'dhcp', address: null, gateway: null })) }
  if (settings.templates[id]) next.appliance = null  // a template from Settings: nothing says it is one
  if (!isAppliance(vm, images)) return next
  if (before) return { ...next, disks: before.disks, modules: before.modules, networks: before.networks }
  return isNew ? { ...next, disks: structuredClone(settings.default_layout?.disks ?? []) } : next
}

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
