import { useEffect, useState } from 'react'
import { api } from '../api'
import { NAME_OK } from '../pages/machineSteps'
import { emptyVM, type ImageOut, type MachineSize, type Settings, type SubnetOut, type VM } from '../types'
import { Field } from './ui'
import { BUILT_FIRST, imageOf } from './WillCreate'

/** A machine for an app: its name, the size the app asks for, and the image and disks from Settings. */
export function machineFor(app: string, taken: string[], size: MachineSize | null | undefined, settings: Settings, images: ImageOut[]): VM {
  const usable = images.filter((i) => !i.appliance)
  const stem = app.replace(/^[^a-z]+/, '').slice(0, 58).replace(/-+$/, '') || 'app'
  let name = stem
  for (let i = 2; taken.includes(name); i++) name = `${stem}-${i}`
  const fresh = emptyVM()
  return {
    ...fresh, name, cores: size?.cores ?? fresh.cores, memory_mb: size?.memory_mb ?? fresh.memory_mb,
    image: usable.some((i) => i.id === settings.default_image) || settings.default_image in settings.templates ? settings.default_image
      : (usable.find((i) => i.versions.length > 0) ?? usable[0])?.id ?? Object.keys(settings.templates)[0] ?? '',
    disk: { size_gb: Math.max(size?.root_gb ?? 0, settings.default_layout?.root_gb ?? fresh.disk.size_gb) },
    disks: structuredClone(settings.default_layout?.disks ?? []),
  }
}

/** The few fields of a machine that is made together with an app. Everything else is as in Settings and can be changed later. */
export default function NewMachineFields({ vm, images, settings, onChange }: { vm: VM; images: ImageOut[]; settings: Settings; onChange: (vm: VM) => void }) {
  const [subnets, setSubnets] = useState<SubnetOut[]>([])
  useEffect(() => { api.subnets().then((r) => setSubnets(r.subnets.filter((s) => s.ranges.length > 0))).catch(() => {}) }, [])
  const { missing } = imageOf(vm, images, settings)
  // not held at a size that works while it is typed: 16 begins with 1
  const number = (v: string, least: number) => Math.max(least, Math.round(Number(v)) || least)
  return (
    <fieldset className="new-machine" aria-label="The new machine">
      <Field label="Name of the machine" hint={NAME_OK.test(vm.name) ? undefined : 'Lowercase letters, digits and hyphens; starts with a letter.'}>
        <input className="mono" value={vm.name} aria-invalid={!NAME_OK.test(vm.name)} onChange={(e) => onChange({ ...vm, name: e.target.value.toLowerCase() })} />
      </Field>
      <Field label="Image" hint={!vm.image ? <>There is no image yet. Add one under <a href="#/images">Images</a>.</> : missing ? BUILT_FIRST : undefined}>
        <select value={vm.image} onChange={(e) => onChange({ ...vm, image: e.target.value })}>
          {images.filter((i) => !i.appliance).map((i) => <option key={i.id} value={i.id}>{i.name}{i.versions.length ? '' : ' (not built yet)'}</option>)}
          {Object.entries(settings.templates).map(([k, t]) => <option key={`t:${k}`} value={k}>{t.label}</option>)}
          {!vm.image && <option value="">(no image yet)</option>}
        </select>
      </Field>
      <div className="app-trio">
        <Field label="Cores"><input type="number" min={1} max={512} value={vm.cores} onChange={(e) => onChange({ ...vm, cores: number(e.target.value, 1) })} /></Field>
        <Field label="Memory (GB)"><input type="number" min={0.5} step={0.5} value={vm.memory_mb / 1024} onChange={(e) => onChange({ ...vm, memory_mb: Math.max(256, Math.round((Number(e.target.value) || 0.5) * 1024)) })} /></Field>
        <Field label="Disk (GB)"><input type="number" min={4} value={vm.disk.size_gb} onChange={(e) => onChange({ ...vm, disk: { ...vm.disk, size_gb: number(e.target.value, 1) } })} /></Field>
      </div>
      {subnets.length > 0 && <Field label="Its address">
        <select value={vm.networks[0]?.subnet ?? ''} onChange={(e) => onChange({ ...vm, networks: [e.target.value ? { mode: 'static', subnet: e.target.value } : { mode: 'dhcp' }] })}>
          <option value="">From DHCP</option>
          {subnets.map((s) => <option key={s.id} value={s.id}>Next free one in {s.name || s.id} ({s.cidr})</option>)}
        </select>
      </Field>}
    </fieldset>
  )
}
