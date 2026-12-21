import type { MachineRef } from './types'

/** The page of a machine: #/hosts/<name> for a physical host, #/vms/<name> for a VM. */
export const machineHref = (name: string, kind?: 'vm' | 'container' | 'host') => `#/${kind === 'host' ? 'hosts' : 'vms'}/${encodeURIComponent(name)}`

/** The same for places that only know the name; `machines` comes from api.machines(). */
export const hrefOf = (machines: MachineRef[], name: string) => machineHref(name, machines.find((m) => m.name === name)?.kind)
