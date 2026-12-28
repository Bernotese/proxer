import type { JobAction } from '../types'

const list = (names: string[]) => names.join(', ')
const are = (names: string[]) => (names.length === 1 ? 'is' : 'are')

/**
 * What a run does with the destroys and replacements of the plan that are not ticked, in the words
 * shown next to the start button. The two differ (backend: VMApplier.run and jobs.skipped_replacements):
 * a VM that is no longer in the spec is simply left alone and the run goes on, while a replacement
 * that is left out fails the run, and a deploy then leaves that machine out of its software stage (jobs.left_out);
 * the others get theirs.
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
      + (action === 'deploy' ? `, and the other machines get their software, but none is installed or configured on ${replaces.length === 1 ? 'it' : 'them'}.` : ', but the spec is not applied for ' + (replaces.length === 1 ? 'it.' : 'them.')))
  }
  return out
}

/**
 * The label of the button that rolls out: the machine it is about, and what it is kept to when that was chosen.
 * `kept` is null for the usual rollout, the only one a physical host has included.
 */
export const rollLabel = (vm?: string, kept?: string | null) => `Roll out${vm ? ` ${vm}` : ''}${kept ? `: ${kept.toLowerCase()}` : ''}`

/** How far a drift check goes: always every machine, also on the page of one. No number while the inventory is not known. */
export const driftReach = (machines: number | null) => (machines != null && machines > 1 ? `all ${machines} machines` : 'all machines')

// A machine was just taken out of the spec: the rollout page then starts with "Infrastructure only", which destroys
// it and leaves the software of the other machines alone. Kept for the one page that opens next.
let removal = false
export const noteRemoval = () => { removal = true }
export const takeRemoval = () => { const r = removal; removal = false; return r }
