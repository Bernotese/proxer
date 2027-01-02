import { liveState } from '../components/LiveStatus'
import type { Tone } from '../components/ui'
import { machineHref } from '../machines'
import { moduleKey } from '../modules'
import { rebootDue } from '../todo'
import type { BackupMachine, BackupOverview, HostOut, MachineState, StatusReport, UpdateReport, VMOut, VMStatus } from '../types'
import { connectionState } from './hostUtils'
import { ago } from './jobUtils'
import { hasUpdates, type MachineFacts, type MachineKind } from './machineFilter'

/** One line of the Machines page, whatever it is: a virtual machine, a container or a physical host. */
export interface MachineItem extends MachineFacts {
  kind: MachineKind; href: string; description: string; tone: Tone | 'none'; text: string; hint?: string; error?: string
  node: string; address: string; addressNote: string; size: string; sizeNote: string
  /** The machine's own modules, and how many the baseline adds. */
  modules: string[]; baseline: string[]
  report?: UpdateReport; st?: VMStatus; vm?: VMOut; host?: HostOut
  /** Its one state (src/states.ts), once it is known. */
  own?: MachineState
  /** The link to its web interface, when the machine says where that is. */
  web?: string
}

const gb = (mb: number) => (mb < 1024 ? `${mb} MB` : `${(mb / 1024).toFixed(mb % 1024 ? 1 : 0)} GB`)

function modulesOf(own: { id: string; instance?: string | null }[], effective: { id: string; source: string }[] | undefined) {
  const mine = own.map(moduleKey)
  return { modules: mine, baseline: (effective ?? []).filter((m) => m.source === 'baseline').map((m) => m.id) }
}

export function vmItem(v: VMOut, live: StatusReport | null, report?: UpdateReport, own?: MachineState): MachineItem {
  const { vm } = v
  const st = live?.vms[vm.name]
  const vmid = st?.vmid ?? vm.vmid ?? null
  const container = vm.type === 'container'
  const { tone, text, hint } = liveState(st, vm, live)
  const address = st?.ipv4[0] ?? v.address ?? ''
  const web = vm.web && (!vm.web.includes('{address}') ? vm.web : address && vm.web.replace('{address}', address))
  return {
    web: web || undefined, name: vm.name, kind: container ? 'container' : 'vm', href: machineHref(vm.name), description: vm.description, tags: vm.tags,
    ips: [...(st?.ipv4 ?? []), ...(v.address ? [v.address] : [])], vmid, state: tone, tone, text, hint, node: st?.node ?? vm.node ?? '',
    address, addressNote: vmid ? `${container ? 'CT' : 'VM'} ${vmid}` : container ? 'container, no ID' : 'no VM ID',
    size: `${vm.cores} CPU, ${gb(vm.memory_mb)}`, sizeNote: `${vm.disk.size_gb} GB disk${vm.imported ? '' : `, ${vm.image}`}`,
    ...modulesOf(vm.modules, v.modules_effective), drift: v.drift, updates: hasUpdates(report), report, st, vm: v, own, is: own?.state, reboot: !!rebootDue(own),
  }
}

/** A host has no power state: what is known about it is whether Proxer can log in. */
export function hostItem(h: HostOut, report?: UpdateReport, own?: MachineState): MachineItem {
  const { host, connection: c } = h
  const { tone, text } = connectionState(c)
  const f = c.facts
  return {
    name: host.name, kind: 'host', href: machineHref(host.name, 'host'), description: host.description, tags: host.tags, ips: [host.address], vmid: null,
    state: tone === 'ok' ? 'up' : tone === 'bad' ? 'lost' : 'away', tone: host.enabled ? tone : 'off', text: host.enabled ? text : `${text}, disabled`,
    error: tone === 'bad' ? c.error ?? undefined : undefined, node: '',
    address: host.address, addressNote: host.ssh_port !== 22 ? `port ${host.ssh_port}` : '',
    size: f ? [f.cpus ? `${f.cpus} CPU` : '', f.memory_mb ? gb(Math.round(f.memory_mb / 102.4) * 102.4) : ''].filter(Boolean).join(', ') : '',
    sizeNote: f ? [f.os_name || f.os_id, f.arch].filter(Boolean).join(', ') : 'not known yet',
    ...modulesOf(host.modules, h.modules_effective), drift: h.drift, updates: hasUpdates(report), report, host: h, own, is: own?.state, reboot: !!rebootDue(own),
  }
}

/** The items per Proxmox node, in the order they come. One that is not created yet goes to the only node, if there is just one. */
export function byNode(items: MachineItem[]): [string, MachineItem[]][] {
  const groups: [string, MachineItem[]][] = []
  for (const m of items) {
    const g = groups.find(([n]) => n === m.node)
    if (g) g[1].push(m); else groups.push([m.node, [m]])
  }
  const unplaced = groups.findIndex(([n]) => n === '')
  if (unplaced >= 0 && groups.length === 2) {
    const [, list] = groups.splice(unplaced, 1)[0]
    groups[0][1].push(...list)
  }
  return groups
}

export type MemoryShare = { name: string; kind: MachineKind; used: number; max: number }
/** The memory of Proxer's machines on a node: what each uses now (nothing while it is stopped) and may take at most, the
 *  one that uses most first. Only those that exist there. */
export function memoryShares(items: MachineItem[], node: string): MemoryShare[] {
  return items.filter((m) => m.node === node && m.st?.found)
    .map((m) => ({ name: m.name, kind: m.kind, used: m.st!.status === 'running' ? m.st!.mem ?? 0 : 0, max: m.st!.maxmem || (m.vm?.vm.memory_mb ?? 0) * 1024 ** 2 }))
    .sort((a, b) => b.used - a.used)
}

/** The backup of a machine in a few words. A missing one is only a fault once there is a backup server. */
export function backupText(b: BackupMachine | undefined, all: BackupOverview | null): { text: string; tone: '' | 'warn' | 'bad' } {
  if (!b || !all || all.error || b.state === 'none') return { text: '', tone: '' }
  const wanted = all.connections.length > 0
  const when = b.last ? ago(b.last.time) : ''
  switch (b.state) {
    case 'ok': return { text: `backup ${when}`, tone: '' }
    case 'overdue': return { text: `backup ${when}`, tone: wanted ? 'warn' : '' }
    case 'failed': return { text: 'backup damaged', tone: 'bad' }
    case 'missing': return { text: 'no backup', tone: wanted ? 'warn' : '' }
    // the storage could not be read: the Backups page says so once, not every row
    default: return { text: '', tone: '' }
  }
}

/** The same for a cell of a table, which says also why there is no backup to speak of: it does not apply, or nobody knows. */
export function backupCell(b: BackupMachine | undefined, all: BackupOverview | null, kind?: MachineKind): { text: string; tone: '' | 'warn' | 'bad'; none?: boolean; why?: string } {
  const says = backupText(b, all), none = (text: string, why: string) => ({ text, tone: '' as const, none: true, why })
  if (says.text) return says
  if (kind === 'host') return none('not covered', 'Proxmox backs up VMs and containers, not hardware')
  if (b?.state === 'none') return b.server ? none('not needed', 'It is the backup server itself') : none('not created yet', 'It is not on Proxmox yet')
  return none('unknown', all?.error ?? 'No backup storage could be read')
}
