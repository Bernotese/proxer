import type { MachineRef } from './types'

/** The page of a machine: #/hosts/<name> for a physical host, #/vms/<name> for a VM. */
export const machineHref = (name: string, kind?: 'vm' | 'container' | 'host') => `#/${kind === 'host' ? 'hosts' : 'vms'}/${encodeURIComponent(name)}`

/** The same for places that only know the name; `machines` comes from api.machines(). */
export const hrefOf = (machines: MachineRef[], name: string) => machineHref(name, machines.find((m) => m.name === name)?.kind)

/** Where the editor of a machine opens with a module ticked in its draft (App.tsx reads the address). */
export const addModulePath = (kind: 'vm' | 'host', machine: string, module: string) =>
  `/${kind === 'host' ? 'hosts' : 'vms'}/${encodeURIComponent(machine)}/add-module/${encodeURIComponent(module)}`
