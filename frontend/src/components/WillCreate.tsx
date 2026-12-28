import type { ReactNode } from 'react'
import { describeDisk, describeVolume } from '../diskLayout'
import { moduleKey, moduleLabel } from '../modules'
import { gb, isContainer } from '../pages/machineSteps'
import type { Baseline, ImageOut, Module, ModuleSelection, Settings, VM } from '../types'

/** The image of a machine by its name, and whether a rollout has to build it first. */
export function imageOf(vm: VM, images: ImageOut[], settings: Settings): { name: string; missing: boolean } {
  if (isContainer(vm)) return { name: vm.image, missing: false }
  const own = images.find((i) => i.id === vm.image)
  const fixed = settings.templates[vm.image]
  return { name: own?.name ?? fixed?.label ?? (vm.image || 'no image yet'), missing: !!own && own.versions.length === 0 && !fixed }
}

export const BUILT_FIRST = 'Not built yet. The rollout builds it first, which takes some minutes.'

/** What a new machine brings, as rows of a list: everything that is not there before the rollout. */
export default function WillCreate({ vm, images, settings, baseline, catalog, appliance, children }: {
  vm: VM; images: ImageOut[]; settings: Settings; baseline: Baseline | null; catalog: Module[]; appliance?: boolean; children?: ReactNode
}) {
  const image = imageOf(vm, images, settings), ct = isContainer(vm)
  const label = (m: ModuleSelection) => moduleLabel(moduleKey(m), catalog.find((x) => x.id === m.id)?.name)
  const fromBaseline = !appliance && baseline?.enabled && vm.baseline !== false && !baseline.exclude.includes(vm.name) ? baseline.modules : []
  const disks = ct ? (vm.container?.volumes ?? []).map(describeVolume) : (vm.disks ?? []).map(describeDisk)
  return (
    <dl className="will-create">
      {image.missing && <><dt>Image</dt><dd>{image.name} <span className="muted">built first, which takes some minutes</span></dd></>}
      <dt>{ct ? 'Container' : 'Virtual machine'}</dt>
      <dd><strong>{vm.name}</strong> on {vm.node || settings.default_node}, from {image.name}
        <span className="sub-line wrap">{vm.cores} vCPU · {gb(vm.memory_mb)} · {vm.disk.size_gb} GB on {vm.disk.storage || settings.default_storage}</span></dd>
      {disks.length > 0 && <><dt>{ct ? 'Volumes' : 'Data disks'}</dt><dd>{disks.map((d) => <div key={d}>{d}</div>)}</dd></>}
      <dt>Network</dt>
      <dd>{vm.networks.map((n, i) => <div key={i}>{n.mode === 'dhcp' ? 'Address from DHCP' : <span className="mono">{n.address || 'no address yet'}</span>} on {n.bridge ?? settings.default_bridge}{n.vlan ? `, VLAN ${n.vlan}` : ''}</div>)}</dd>
      {(vm.dns_names ?? []).length > 0 && <><dt>Further names</dt><dd>{vm.dns_names!.join(', ')}</dd></>}
      {!appliance && <><dt>Users</dt><dd>{[...(vm.users ?? []).map((u) => u.name), `${vm.user} (Proxer’s login)`].join(', ')}</dd></>}
      {fromBaseline.length > 0 && <><dt>From the baseline</dt><dd>{fromBaseline.map(label).join(', ')}</dd></>}
      {vm.modules.length > 0 && <><dt>Modules</dt><dd>{vm.modules.map(label).join(', ')}</dd></>}
      {children}
    </dl>
  )
}
