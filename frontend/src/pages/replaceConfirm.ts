// What the person confirms before VMs are replaced, and what the run gets to compare with its own plan
// (options.replace_vms, models.ReplaceConfirm). The server plans again when the run starts: a VM, a
// reason or a disk that is not in here stops the run before it changes anything.
import type { Change } from '../types'

export interface ReplaceConfirm {
  vmid: number
  changes: { field: string; current: string | null; desired: string | null; loses: string[] }[]
}

const text = (v: unknown): string | null => (v === null || v === undefined ? null : String(v))

/** The replace changes of the plan on screen, grouped by VM. */
export function replaceConfirms(changes: Change[]): ReplaceConfirm[] {
  const byVm = new Map<number, ReplaceConfirm>()
  for (const c of changes) {
    if (c.kind !== 'replace' || !c.vmid) continue
    const entry = byVm.get(c.vmid) ?? { vmid: c.vmid, changes: [] }
    entry.changes.push({ field: c.field ?? '', current: text(c.current), desired: text(c.desired), loses: c.loses ?? [] })
    byVm.set(c.vmid, entry)
  }
  return [...byVm.values()]
}

/** One block per VM for the confirm dialog: why it is rebuilt and every disk that goes with it. */
export function replaceLines(changes: Change[]): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const c of changes) {
    if (c.kind !== 'replace') continue
    const who = `${c.vm}${c.vmid ? ` (#${c.vmid})` : ''}`
    out.push(`• ${who}: ${c.spec_field ?? c.field} ${text(c.current) ?? '–'} → ${text(c.desired) ?? '–'}`)
    if (!seen.has(who) && c.loses?.length) out.push(`   deleted with it: ${c.loses.join(', ')}`)
    if (!seen.has(who) && c.backup) out.push(`   last backup: ${c.backup.text}`)
    seen.add(who)
  }
  return out
}

/** One block per machine that is destroyed because the spec no longer has it: every disk that goes, and its newest backup. */
export function destroyLines(changes: Change[]): string[] {
  const out: string[] = []
  for (const c of changes) {
    if (c.kind !== 'destroy') continue
    out.push(`• ${c.vm}${c.vmid ? ` (#${c.vmid})` : ''}`)
    if (c.loses?.length) out.push(`   deleted with it: ${c.loses.join(', ')}`)
    if (c.backup) out.push(`   last backup: ${c.backup.text}`)
  }
  return out
}
