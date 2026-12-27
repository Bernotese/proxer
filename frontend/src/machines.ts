import { baseId } from './modules'
import type { MachineRef, Module, ModuleSelection, VMOut } from './types'

/** The page of a machine: #/hosts/<name> for a physical host, #/vms/<name> for a VM. */
export const machineHref = (name: string, kind?: 'vm' | 'container' | 'host') => `#/${kind === 'host' ? 'hosts' : 'vms'}/${encodeURIComponent(name)}`

/** The same for places that only know the name; `machines` comes from api.machines(). */
export const hrefOf = (machines: MachineRef[], name: string) => machineHref(name, machines.find((m) => m.name === name)?.kind)

/** Where the editor of a machine opens with a module ticked in its draft (App.tsx reads the address). */
export const addModulePath = (kind: 'vm' | 'host', machine: string, module: string) =>
  `/${kind === 'host' ? 'hosts' : 'vms'}/${encodeURIComponent(machine)}/add-module/${encodeURIComponent(module)}`

/**
 * What "Add to a machine…" does in the editor of a machine. `tick`: the module goes into the draft; otherwise `note` says
 * why nothing was ticked. `show`: the modules are opened. The address is typed by anybody, so the editor decides again
 * what the picker decided: a module the machine has (its own, the baseline's or an app's) is not ticked a second time,
 * which would put the machine's values over the inherited ones, and a helper of an app is Proxer's to add.
 */
export function addModuleDraft(id: string, catalog: Module[], own: ModuleSelection[], effective: VMOut['modules_effective']): { tick: boolean; show: boolean; note: string } {
  const mod = catalog.find((m) => m.id === id)
  if (!mod) return { tick: false, show: false, note: `There is no module “${id}” in the workspace: nothing was ticked.` }
  if (mod.helper_for?.length) return { tick: false, show: false, note: `${mod.name} is added by Proxer with an app that needs it: nothing was ticked.` }
  if (own.some((m) => m.id === id)) return { tick: false, show: true, note: `${mod.name} is on this machine already.` }
  const other = effective.find((m) => baseId(m.id) === id)
  if (other) return { tick: false, show: true, note: `${mod.name} runs on this machine already, from ${other.source === 'baseline' ? 'the baseline' : 'an app'}: nothing was ticked.` }
  return { tick: true, show: true, note: '' }
}
