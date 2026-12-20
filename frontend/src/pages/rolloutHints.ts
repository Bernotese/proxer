import type { JobAction } from '../types'

const list = (names: string[]) => names.join(', ')
const are = (names: string[]) => (names.length === 1 ? 'is' : 'are')

/**
 * What a run does with the destroys and replacements of the plan that are not ticked, in the words
 * shown next to the start button. The two differ (backend: VMApplier.run and jobs.skipped_replacements):
 * a VM that is no longer in the spec is simply left alone and the run goes on, while a replacement
 * that is left out fails the run, and a deploy then skips the software stage for every machine.
 * `destroys` and `replaces` are the machines of a plan the action applies; pass none for an action
 * that does not touch Proxmox.
 */
export function skipHints(action: JobAction, destroys: string[], replaces: string[], allow: { destroy: boolean; replace: boolean }): string[] {
  if (action !== 'apply' && action !== 'deploy') return []
  const out: string[] = []
  if (destroys.length && !allow.destroy) {
    out.push(`Without the tick ${list(destroys)} ${are(destroys)} left as ${destroys.length === 1 ? 'it is' : 'they are'} on Proxmox; the run does not fail because of that.`)
  }
  if (replaces.length && !allow.replace) {
    out.push(`Without the tick ${list(replaces)} ${are(replaces)} not replaced and the run fails: the other changes on Proxmox are still made`
      + (action === 'deploy' ? ', but no software is installed or configured on any machine.' : ', but the spec is not applied for ' + (replaces.length === 1 ? 'it.' : 'them.')))
  }
  return out
}

/**
 * The label of the start button. A drift check always compares the whole inventory, also when the page
 * shows one machine, so there the button names that reach instead of the machine. `machines` is the
 * number of machines in the inventory, or null while it is not known: then the label gives no number.
 */
export function startLabel(action: JobAction, verb: string, vm?: string, machines?: number | null): string {
  if (!vm) return verb
  if (action !== 'drift') return `${verb} ${vm}`
  return machines != null && machines > 1 ? `Check drift on all ${machines} machines` : 'Check drift on all machines'
}
