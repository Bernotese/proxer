import { useEffect, useRef, useState } from 'react'
import { ask } from '../components/Confirm'
import NeedsModule from '../components/NeedsModule'
import { api, ApiError } from '../api'
import { Card, CodeBlock, ErrorBox, Field, FormArea, Led, ListInput, ReadOnlyNote, type Tone } from '../components/ui'
import FitWarnings from '../components/FitWarnings'
import { changeValue, fieldLabel, fieldWord } from '../changes'
import PlanTable from '../components/PlanTable'
import { Icon } from '../components/icons'
import RunButtons from '../components/RunButtons'
import RenameMachine from '../components/RenameMachine'
import ModuleSelector from './ModuleSelector'
import { moduleKey, moduleLabel } from '../modules'
import { addModuleDraft } from '../machines'
import { go, replaceAddress, setFlash, useDirtyGuard } from '../router'
import { noteRemoval } from './rolloutHints'
import { dialogOpen, MOD } from '../shortcuts'
import { useRole } from '../me'
import { machineText, useOpenChanges } from '../openChanges'
import { savedLabel, useLastSave } from '../saveState'
import { SaveNote } from '../components/SaveNote'
import UsageCard from '../components/UsageCard'
import { usageQuestion } from '../usage'
import { LivePanel, useLiveStatus } from '../components/LiveStatus'
import StateLine, { NextStep } from '../components/StateLine'
import { machineState, useStates } from '../states'
import GlideTabs from '../components/GlideTabs'
import { DraftNote, discard, LeftOut } from '../components/Drafts'
import { DataDisksEditor } from '../components/DiskLayout'
import DocsLink from '../components/DocsLink'
import SshKeysInput from '../components/SshKeysInput'
import MachineOverview from '../components/MachineOverview'
import { ServiceLogin, UsersEditor } from '../components/UsersEditor'
import SubnetPick from '../components/SubnetPick'
import WillCreate, { BUILT_FIRST, imageOf } from '../components/WillCreate'
import { VolumesEditor } from '../components/VolumesEditor'
import { describeDisk, describeVolume } from '../diskLayout'
import { useDraft } from '../drafts'
import { emptyVM, MAX_NICS, type Baseline, type ContainerTemplates, type Draft, type ImageOut, type Module, type ModuleSelection, type Network, type NodesInfo, type PlanPreview, type Settings, type VM, type VMOut } from '../types'
import { emptyContainer, gb, isContainer, NAME_OK, isAppliance, nounOf, sizeOf, sizesFor, STEPS, stepsFor, withImage, type Step } from './machineSteps'

/** The rule before a replace, in the words of Settings. */
const BACKUP_RULES = { block: 'Do not replace without a current backup', warn: 'Show the last backup and warn', off: 'Do not check' } as const
const CIDR = /^\d{1,3}(\.\d{1,3}){3}\/\d{1,2}$/
/** What the API said when it refused the draft itself (422), else nothing: any other failure leaves the plan unknown. */
const refused = (e: unknown) => (e instanceof ApiError && e.status === 422 ? e.message : undefined)

/** The draft of a copy. A card in a known subnet gets the next free address there; without one the field stays open. */
async function copyOf(from: string): Promise<{ vm: VM; notes: string[] }> {
  const { vm, notes } = await api.copyVm(from)
  const networks: Network[] = []
  for (const { subnet, ...card } of vm.networks) {
    if (subnet) {
      try {
        const r = await api.nextAddress(subnet, networks.flatMap((n) => (n.address ? [n.address.split('/')[0]] : [])))
        card.address = r.addresses[0]
      } catch (e) { notes.push(`No free address found in the subnet ${subnet}: ${(e as Error).message}`) }
    }
    networks.push(card)
  }
  return { vm: { ...emptyVM(), ...vm, networks }, notes }
}

/** `from`: a new machine that starts as a copy of this one; `draft`: one that was begun earlier. */
export default function VmEditor({ name, from, draft: draftId, addModule, modulesFirst }: { name?: string; from?: string; draft?: string; addModule?: string; modulesFirst?: boolean }) {
  const isNew = !name
  const [vm, setVm] = useState<VM | null>(isNew && !from && !draftId ? emptyVM() : null)
  const [opened, setOpened] = useState<Draft | null>(null)
  const [notes, setNotes] = useState<string[]>([])  // what the copy leaves out
  const [renaming, setRenaming] = useState(false)
  const [address, setAddress] = useState<string | null>(null)
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [effective, setEffective] = useState<VMOut['modules_effective']>([])
  const [warnings, setWarnings] = useState<string[]>([])  // about its modules, as it was saved
  const [settings, setSettings] = useState<Settings | null>(null)
  const [catalog, setCatalog] = useState<Module[]>([])
  const [catalogRead, setCatalogRead] = useState(false)  // an empty catalog is an answer too
  const [images, setImages] = useState<ImageOut[]>([])
  const [nodes, setNodes] = useState<NodesInfo | null>(null)
  const [baseline, setBaseline] = useState<Baseline | null>(null)
  const [picked, setStep] = useState<Step | 'overview'>(name ? 'overview' : 'basics')  // what is there first, the settings after it
  const [reached, setReached] = useState(0)  // a new machine: the furthest step opened so far
  const [blueprint, setBlueprint] = useState(false)
  const [customSize, setCustomSize] = useState(false)
  const [savedBoot, setSavedBoot] = useState(0)  // the boot disk as saved: a size card never goes below it
  // the data disk sizes of the machine as it was saved: those disks only grow
  const [savedDisks, setSavedDisks] = useState<number[]>([])
  const [savedVolumes, setSavedVolumes] = useState<Record<string, number>>({})  // the same for a container, per mount point
  const [templates, setTemplates] = useState<ContainerTemplates | null>(null)  // what containers can be made from
  const [preview, setPreview] = useState<Record<string, string>>({})
  const [previewFile, setPreviewFile] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)  // the machine or the settings: without them there is no form
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const lastSave = useLastSave()
  const [dirty, setDirty] = useState(false)
  // Counts the edits. The fields stay usable while a save is on its way: its answer only becomes the draft
  // (and only then are the changes "saved") when nothing was edited since the request left.
  const edits = useRef(0)
  const busy = useRef(false)
  // What Proxmox would do with the machine as edited: is the change a replace, is an imported VM managed yet?
  const [impact, setImpact] = useState<PlanPreview | null>(null)
  const [impactTick, setImpactTick] = useState(0)
  const live = useLiveStatus(name)
  const states = useStates(), own = name ? machineState(states, name) : undefined
  const { can, canWrite: allMachines, limited, admin, role } = useRole()
  const canWrite = can(name)
  const draft = useDraft('machine', isNew && canWrite ? vm : null, dirty, opened)
  // what the server keeps is not lost
  const leave = useDirtyGuard(dirty && canWrite && !(isNew && draft.state === 'saved'))

  const keepSizes = (v: VM) => {
    setSavedBoot(v.disk.size_gb)
    setSavedDisks((v.disks ?? []).map((d) => d.size_gb))
    setSavedVolumes(Object.fromEntries((v.container?.volumes ?? []).map((x) => [x.mount, x.size_gb])))
  }

  useEffect(() => {
    const fail = (e: Error) => { setError(e.message); setLoadFailed(true) }
    const loaded = api.settings().then((st) => {
      setSettings(st)
      // a new machine starts with the SSH user, the default image and the default disk layout from Settings
      if (!name && !from && !draftId) setVm((v) => (v ? {
        ...v, image: v.image || st.default_image,
        disk: { ...v.disk, size_gb: st.default_layout?.root_gb ?? v.disk.size_gb }, disks: structuredClone(st.default_layout?.disks ?? []),
      } : v))
      return st
    }).catch(fail)
    api.modules().then((c) => { setCatalog(c); setCatalogRead(true) }).catch((e) => setError(e.message))
    const listed = api.images().then(async (r) => {
      setImages(r.images)
      const st = await loaded
      // without a default image a new machine starts with one that exists: the first built one, else the first one
      if (!name && !from && !draftId && st) setVm((v) => {
        if (!v) return v
        const id = v.image || ((r.images.find((i) => i.versions.length > 0) ?? r.images[0])?.id ?? '')
        return r.images.find((i) => i.id === id)?.appliance ? withImage(v, id, r.images, st, true) : { ...v, image: id }
      })
      return r.images
    }).catch(() => [])
    if (from) Promise.all([copyOf(from), loaded, listed]).then(async ([c, st, all]) => {
      setNotes(c.notes)
      if (c.vm.image || !st) return setVm(c.vm)
      // a machine that was imported has no image or template to hand on
      if (isContainer(c.vm)) {
        const image = await api.containerTemplates(c.vm.node).then((t) => t.default).catch(() => '')
        return setVm({ ...c.vm, image: image || 'debian-13-standard' })
      }
      const image = st.default_image || ((all.find((i) => i.versions.length > 0) ?? all[0])?.id ?? '')
      setVm(withImage(c.vm, image, all, st, false))  // false: it keeps the size of the original
    }).catch(fail)
    if (draftId) api.draft(draftId).then((d) => { setOpened(d); setVm({ ...emptyVM(), ...d.data }) }).catch(fail)
    api.nodes().then(setNodes).catch(() => {})
    api.baseline().then((r) => setBaseline(r.baseline)).catch(() => {})
    if (name) api.vm(name).then((r) => { setVm(r.vm); setAddress(r.address); keepSizes(r.vm); setSecretsSet(r.secrets_set); setEffective(r.modules_effective ?? []); setWarnings(r.module_warnings ?? []) }).catch(fail)
  }, [name, from, draftId])

  // the images may arrive after the step was opened, and an appliance has no modules
  const step: Step | 'overview' = picked === 'modules' && vm && isAppliance(vm, images) ? 'network' : picked
  const beforeAppliance = useRef<VM | null>(null)

  // DHCP may have given it another address since the page was opened: ask again which one is the machine's
  const ips = name ? live?.vms[name]?.ipv4 ?? [] : []
  const ipsKey = ips.join(' ')
  useEffect(() => {
    if (!name || !ipsKey) return
    let current = true
    api.vm(name, true).then((r) => { if (current) setAddress(r.address) }).catch(() => {})
    return () => { current = false }
  }, [name, ipsKey])

  // The system templates come from Proxmox and take a moment: read them only once a container is edited.
  const ct = !!vm && isContainer(vm)
  const templateNode = vm?.node
  useEffect(() => {
    if (!ct) return
    let current = true
    api.containerTemplates(templateNode).then((t) => { if (current) setTemplates(t) })
      .catch((e) => { if (current) setTemplates({ ok: false, error: (e as Error).message, default: '', templates: [] }) })
    return () => { current = false }
  }, [ct, templateNode])

  // Live IaC preview, debounced. Every request gets a number and only the answer to the latest one is shown:
  // a slow answer to an older draft cannot replace a newer one.
  const timer = useRef<number | undefined>(undefined)
  const previewSeq = useRef(0)
  useEffect(() => {
    if (!vm) return
    window.clearTimeout(timer.current)
    const seq = ++previewSeq.current
    timer.current = window.setTimeout(() => {
      api.preview({ ...vm, name: vm.name || 'new-vm' }).then((p) => { if (seq === previewSeq.current) setPreview(p) }).catch(() => {})
    }, 300)
  }, [vm])

  // The fields that can mean a replace and those that may not fit on the node (size, disks, addresses) ask Proxmox
  // again, debounced; so do a save, a hand-over and "Check again". The review step shows the whole plan, so there every
  // edit asks. Each question gets a number: only the answer to the latest one counts, and until it is there the review
  // step shows no plan instead of the one of an older draft. A failed question leaves the effect unknown, not harmless.
  const impactTimer = useRef<number | undefined>(undefined)
  const impactSeq = useRef(0)
  const [checked, setChecked] = useState<{ key: string; ok: boolean; invalid?: string } | null>(null)  // the question last answered
  const [image, storage, node, vmid, imported] = [vm?.image, vm?.disk.storage, vm?.node, vm?.vmid, vm?.imported]
  const disksKey = JSON.stringify([vm?.type, vm?.disks ?? [], vm?.container ?? null, vm?.disk.size_gb])
  // an address that is still being typed is no question yet
  const sizeKey = JSON.stringify([vm?.name, vm?.appliance, vm?.cores, vm?.memory_mb, vm?.started, vm?.networks.map((n) => (n.mode === 'static' && CIDR.test((n.address ?? '').trim()) ? n.address : null))])
  const planNow = !!name || NAME_OK.test(vm?.name ?? '')
  const planKey = JSON.stringify([image, storage, node, vmid, imported, disksKey, sizeKey, step === 'review' ? vm : null, impactTick])
  // `invalid`: the API refused the draft itself (a field is wrong). Proxmox was not asked, so nothing is unknown about it.
  const impactState = checked?.key !== planKey ? 'checking' : checked.ok ? 'known' : checked.invalid ? 'invalid' : 'unknown'
  useEffect(() => {
    if (!planNow || !vm) return
    const seq = ++impactSeq.current
    impactTimer.current = window.setTimeout(() => {
      api.planPreview(vm)
        .then((p) => { if (seq === impactSeq.current) { setImpact(p); setChecked({ key: planKey, ok: true }) } })
        .catch((e) => { if (seq === impactSeq.current) { setImpact(null); setChecked({ key: planKey, ok: false, invalid: refused(e) }) } })
    }, 400)
    return () => window.clearTimeout(impactTimer.current)
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- planKey holds every field that changes what is shown
  }, [planNow, planKey])

  const set = (patch: Partial<VM>) => { edits.current += 1; setSaved(false); setDirty(true); setVm((v) => (v ? { ...v, ...patch } : v)) }
  // Came from a module ("Add to a machine…"): its box is ticked in the draft and the modules are shown. Saving is the person's.
  // `ticked`: the module this was done for, so another one asked for on the open page is ticked too. The note about a
  // ticked module goes with the tick: unticked or saved, it has nothing to say any more.
  const ticked = useRef<string | null>(null)
  const [tickedNote, setTickedNote] = useState<{ text: string; module?: string } | null>(null)
  useEffect(() => {
    if (!addModule || ticked.current === addModule || !vm || isNew || !catalogRead) return
    ticked.current = addModule
    // the address is the machine's own again: a reload does not tick a second time
    replaceAddress(`/vms/${encodeURIComponent(vm.name)}`)
    if (vm.appliance) { setTickedNote({ text: `${vm.name} is an appliance: Proxer installs no modules on it.` }); return }
    const draft = addModuleDraft(addModule, catalog, vm.modules, effective)
    if (draft.show) setStep('modules')
    if (!draft.tick) { setTickedNote({ text: draft.note }); return }
    set({ modules: [...vm.modules, { id: addModule, inputs: {} }] })
    const label = catalog.find((m) => m.id === addModule)?.name
    setTickedNote({ text: `${label} is ticked below. Fill in its values, then save; the next rollout installs it.`, module: addModule })
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- `effective` arrives with `vm`
  }, [vm, addModule, catalog, catalogRead])

  // #/vms/<name>/modules (the page Variables links so): the editor opens on its modules
  const loaded = !!vm, noModules = !!vm?.appliance
  useEffect(() => { if (modulesFirst && loaded && !isNew && !noModules) setStep('modules') }, [modulesFirst, loaded, isNew, noModules])

  // Only the first load gets here: later answers replace `vm` and `settings`, nothing empties them again.
  if (!vm || !settings) return <EditorLoading name={name} error={error} failed={loadFailed} />

  const storages = (nodes?.storages ?? []).filter((x) => String(x.content ?? '').includes(ct ? 'rootdir' : 'images')).map((x) => x.storage)
  const bridges = nodes?.bridges ?? []

  const noun = nounOf(vm)
  const appliance = isAppliance(vm, images)
  const steps = stepsFor(appliance)
  const source = ct ? 'template' : 'image'
  const replaceText = (cs: PlanPreview['replace']) => cs.map((c) => `${fieldWord(c.spec_field ?? c.field ?? '')} ${changeValue(c.spec_field ?? c.field ?? '', c.current, c.desired)}`).join(', ')
  const save = async (then?: 'rollout') => {
    if (busy.current) return  // a second Ctrl+Enter while the first save is still running
    busy.current = true
    setSaving(true); setError(null)
    const sent = edits.current  // `vm` of this render is what is checked and saved, whatever is typed from here on
    try {
      if (!isNew) {
        // Ask Proxmox with exactly what is saved: a change of image, storage or node replaces an existing VM.
        const seq = ++impactSeq.current
        window.clearTimeout(impactTimer.current)
        let invalid: string | undefined
        const now = await api.planPreview(vm).catch((e) => { invalid = refused(e); return null })
        if (seq === impactSeq.current) { setImpact(now); setChecked({ key: planKey, ok: !!now, invalid }) }
        // A field the API refuses: the save would be refused with the same words, so they are said now.
        if (invalid) throw new Error(invalid)
        // No answer: nobody knows whether this save means a replace. That is said, and the person decides.
        if (!now && !await ask(`Proxer could not ask Proxmox what this change does to ${vm.name}, so it may replace the ${noun}.\n\nIf it does, the next rollout with “Allow replacing” ticked destroys the ${noun} and builds it again: all data on its disks is lost. Saving alone changes nothing on Proxmox, and the rollout page shows the plan first.`, { action: 'Save anyway', title: 'Save without the check?' })) return
        if (now?.replace.length && !await ask(`Saving this means ${vm.name} is replaced: ${replaceText(now.replace)}.\n\nSaving alone changes nothing on Proxmox. The next rollout with “Allow replacing” ticked destroys ${noun} ${now.vmid ?? ''} and builds it again from the ${source}: all data on its disks is lost. Without that tick, “Roll out” and “Infrastructure only” fail for this machine; “Software only” still runs.`, { action: 'Save anyway', title: `Save ${vm.name} although it is replaced?` })) return
      }
      const r = isNew ? await api.createVm(vm) : await api.saveVm(vm)
      keepSizes(r.vm); setSecretsSet(r.secrets_set); setEffective(r.modules_effective ?? []); setImpactTick((n) => n + 1)
      // Edited while the request was on its way: the draft is newer than what was saved. It stays as typed and
      // stays unsaved, so the button and the question before leaving the page still stand for it.
      setWarnings(r.module_warnings ?? [])
      if (edits.current === sent) { setVm(r.vm); setSaved(true); setDirty(false) }
      setTickedNote((n) => (n?.module ? null : n))
      if (isNew) { void draft.drop(); leave(); go(then === 'rollout' ? `/rollout/${encodeURIComponent(r.vm.name)}` : `/vms/${r.vm.name}`) }
    } catch (e) { setError((e as Error).message); window.scrollTo({ top: 0 }) } finally { busy.current = false; setSaving(false) }
  }
  const remove = async () => {
    if (!name || !await ask(`Remove ${name} from the spec? The ${noun} stays on Proxmox until a rollout with “Allow destroying” ticked.${await usageQuestion('machine', name)}`, { action: 'Remove', danger: true })) return
    try {
      const r = await api.deleteVm(name)
      // the VM is still on Proxmox: the rollout page shows it as "destroy" and is where it gets removed
      setFlash(`${name} was removed from the spec. ${r.note || 'Proxer found nothing for it on Proxmox; if one exists after all, it is listed below as “destroy”.'} “Infrastructure only” is chosen, so no software runs on the other machines.`)
      noteRemoval()
      leave(); go('/rollout')
    } catch (e) { setError((e as Error).message) }
  }
  const manage = async () => {
    if (!vm.vmid || !await ask(`Let Proxer manage ${noun} ${vm.vmid} (${vm.name})?\n\nThis adds the ${ct ? 'tags “proxer” and “proxer-ct”' : 'tag “proxer”'} to the ${noun} on Proxmox, nothing else. From then on rollouts change the ${noun} to match this spec (review the plan first), modules and updates can run on it, and it can be stopped or destroyed from Proxer.\n\nTo take it back, remove the tag in Proxmox.`, { action: 'Let Proxer manage' })) return
    setError(null)
    try { await api.manageVm(vm.name, vm.vmid); setImpactTick((n) => n + 1) } catch (e) { setError((e as Error).message) }
  }
  const replaces = impact?.replace ?? []
  const checkAgain = <button onClick={() => setImpactTick((n) => n + 1)}>Check again</button>
  // Proxmox has this VM: some fields of the spec can no longer change it in place
  const exists = !isNew && !!live?.vms[vm.name]?.found
  // The type is chosen before the machine exists. Each type starts with its own image, size and disks.
  const setType = (type: 'vm' | 'container') => {
    if (type === (vm.type ?? 'vm')) return
    setCustomSize(false)
    if (type === 'container') {
      const small = sizesFor({ type })[0]
      set({ type, container: emptyContainer(), image: templates?.default || 'debian-13-standard', disks: [], cores: small.cores, memory_mb: small.memory_mb, disk: { size_gb: small.disk_gb } })
    } else {
      const fresh = emptyVM()
      const image = settings.default_image || (images.find((i) => i.versions.length > 0) ?? images[0])?.id || ''
      const next: VM = {
        ...vm, type, container: null, image, cores: fresh.cores, memory_mb: fresh.memory_mb,
        disk: { size_gb: settings.default_layout?.root_gb ?? fresh.disk.size_gb }, disks: structuredClone(settings.default_layout?.disks ?? []),
      }
      set(images.find((i) => i.id === image)?.appliance ? withImage(next, image, images, settings, true) : next)
    }
  }
  const options = vm.container ?? emptyContainer()
  const setOptions = (patch: Partial<typeof options>) => set({ container: { ...options, ...patch } })
  const noImage = images.length === 0 && Object.keys(settings.templates).length === 0

  const files = Object.keys(preview)
  const at = steps.findIndex(([id]) => id === step)
  const nameError = !vm.name ? 'Give the machine a name first.' : NAME_OK.test(vm.name) ? null : 'Lowercase letters, digits and hyphens; starts with a letter, ends with a letter or digit.'
  const open = (i: number) => { setStep(steps[i][0]); setReached((r) => Math.max(r, i)); window.scrollTo({ top: 0 }) }
  const next = () => { if (!(isNew && nameError)) open(Math.min(at + 1, steps.length - 1)) }
  const review = step === 'review', overview = step === 'overview'
  const pickImage = (id: string) => {
    if (!appliance) beforeAppliance.current = vm
    set(withImage(vm, id, images, settings, isNew, beforeAppliance.current))
  }
  const forward = () => { if (!canWrite) return; if (isNew && !review) next(); else if (!saving) save(isNew ? 'rollout' : undefined) }
  // A disk only grows. On a machine that exists a size card therefore sets cores and memory and keeps a larger disk.
  const diskOf = (z: { disk_gb: number }) => (exists ? Math.max(savedBoot, z.disk_gb) : z.disk_gb)
  const size = customSize ? undefined : sizeOf(vm) ?? sizesFor(vm).find((z) => z.cores === vm.cores && z.memory_mb === vm.memory_mb && diskOf(z) === vm.disk.size_gb)
  const planErrors = impactState === 'known' ? (impact?.changes ?? []).filter((c) => c.kind === 'error') : []
  const { name: imageName, missing: notBuilt } = imageOf(vm, images, settings)
  const baselineOn = !appliance && !!baseline?.enabled && baseline.modules.length > 0 && vm.baseline !== false && !baseline.exclude.includes(vm.name)
  const moduleName = (m: ModuleSelection) => moduleLabel(moduleKey(m), catalog.find((x) => x.id === m.id)?.name)
  const changes = impact?.changes ?? []

  const blueprintCard = (
    <Card title="Blueprint" actions={<span className="muted small">live: spec file, Proxmox settings, module steps</span>}>
      <div className="tabs">
        {files.map((f, i) => <button key={f} className={previewFile === i ? 'tab active' : 'tab'} onClick={() => setPreviewFile(i)}>{f.startsWith('vms/') ? f.split('/').pop() : f}</button>)}
      </div>
      <CodeBlock code={preview[files[previewFile]] ?? ''} />
    </Card>
  )

  return (
    <>
      <header className="page-head">
        <div>
          <a className="muted small" href="#/machines">← Machines</a>
          <div className="title-row">
            <h1>{!isNew ? vm.name : from ? `Copy of ${from}` : 'New machine'}</h1>
            {own && <span className="page-facts" role="status"><StateLine s={own} /></span>}
            {isNew && <DraftNote draft={draft} />}
            {isNew && <span className="page-facts">Step {at + 1} of {steps.length}: {steps[at][1]}</span>}
          </div>
        </div>
        <div className="row gap wrap">
          {own && own.next !== 'rollout' && !dirty && <NextStep s={own} spec={vm} />}
          {!isNew && <RunButtons target={vm.name} />}
          {!isNew && allMachines && <button title="A new machine with the same settings, without its data" onClick={() => go(`/vms/new/${encodeURIComponent(vm.name)}`)}>Duplicate</button>}
          {!isNew && allMachines && <button disabled={dirty} title={dirty ? 'Save or drop your changes first' : 'Another name, everywhere at once'} onClick={() => setRenaming(true)}>Rename…</button>}
          {can(name, 'delete') && !isNew && <button className="danger" title="Out of the spec. It stays on Proxmox until a rollout destroys it." onClick={remove}>Remove</button>}
          {isNew && (draft.state === 'none' ? <button onClick={() => go('/machines')}>Cancel</button>
            : <button onClick={async () => { if (await discard(vm.name)) { await draft.drop(); leave(); go('/machines') } }}>Discard draft</button>)}
          {!canWrite ? <ReadOnlyNote role={role} />
            : !isNew && (!overview || dirty) && <button className="primary" disabled={saving} title={`${MOD}+Enter`} onClick={() => save()}>{saving ? 'Saving…' : saved ? savedLabel(lastSave?.pending) : dirty ? 'Save & commit •' : 'Save & commit'}</button>}
          {saved && !saving && <SaveNote />}
        </div>
      </header>
      <EditorKeys onForward={forward} onBlueprint={review || overview ? undefined : () => setBlueprint((b) => !b)} />
      <ErrorBox error={error} />
      {isNew && <LeftOut names={opened?.left_out ?? []} />}
      {tickedNote && (!tickedNote.module || vm.modules.some((m) => m.id === tickedNote.module)) && <p className="status-line" role="status"><Led tone="busy" />{tickedNote.text}</p>}
      {renaming && <RenameMachine name={vm.name} kind={ct ? 'container' : 'vm'} onClose={() => setRenaming(false)} />}
      {notes.length > 0 && <div className="stack-gap"><Card title="Before you save the copy"><ul className="plain-list">{notes.map((n) => <li key={n}>{n}</li>)}</ul></Card></div>}
      {warnings.map((w) => <div key={w} className="warn small" style={{ marginBottom: 14 }}>{w}</div>)}
      {limited && canWrite && <p className="muted small">You can change size, disks, image and software. The rest needs access to every machine.</p>}
      {planNow && (!isNew || review) && impactState === 'unknown' && (
        <div className="warn stack-tight" role="alert" style={{ marginBottom: 14 }}>
          <span>
            <strong>Effect unknown.</strong> Proxmox did not answer, so{dirty ? ' saving this change' : ' the saved spec'} may replace the {noun}, with all data on its disks.
          </span>
          <span>{checkAgain}</span>
        </div>
      )}
      {!isNew && planErrors.length > 0 && (
        <div className="error" role="alert">
          <Icon name="alert" />
          <span>
            <strong>{dirty ? 'Saving this change puts an error into the plan' : 'The plan for this machine has an error'}: {planErrors.map((c) => `${fieldLabel(c.spec_field ?? c.field ?? '')} ${c.note ?? ''}`.trim()).join('; ')}.</strong>{' '}
            While it is there, no rollout to Proxmox starts, for this machine or for all of them. {dirty ? 'Set the value back before saving.' : 'Set the value back and save.'}
          </span>
        </div>
      )}
      {replaces.length > 0 && (
        <div className="error" role="alert">
          <Icon name="alert" />
          <span>
            <strong>{dirty ? `Saving this change means the ${noun} is replaced` : 'This machine is waiting to be replaced'}: {replaceText(replaces)}.</strong>{' '}
            The next rollout with “Allow replacing” ticked destroys {noun} {impact?.vmid} and builds it again from the {source}. <strong>All data on its disks is lost.</strong>{' '}
            Without that tick, “Roll out” and “Infrastructure only” fail for this machine; “Software only” still runs. To keep the {noun}, {dirty ? 'set the value back before saving' : 'set the value back, or adopt it from the drift list'}. <DocsLink to="replace" />
          </span>
        </div>
      )}
      {vm.imported && (
        <div className="warn stack-tight" role="status" style={{ marginBottom: 14 }}>
          <span><strong>Imported from Proxmox.</strong> Proxer never replaces or rebuilds this {noun}. <DocsLink to="manage" /></span>
          {impact?.unmanaged && (
            <>
              <span><strong>Not managed yet:</strong> without the tag <code>{ct ? 'proxer-ct' : 'proxer'}</code> Proxer only reads it.</span>
              {admin
                ? <span><button onClick={manage} title="Adds Proxer’s tag on Proxmox. Nothing else changes until the next rollout.">Let Proxer manage this {noun}…</button></span>
                : <span className="muted small">Only an admin can hand the {noun} over to Proxer.</span>}
            </>
          )}
        </div>
      )}
      {!isNew && <div className="stack-gap"><Card className={live ? undefined : 'live-wait'}><LivePanel vm={vm} report={live} address={address} proxmox={settings.proxmox_endpoint}
        web={vm.web ?? (vm.imported ? null : images.find((i) => i.id === vm.image)?.web)} /></Card></div>}

      {isNew ? (
        <ol className="steps" aria-label="Steps">
          {steps.map(([id, label], i) => {
            const done = i < at || (i <= reached && i !== at)
            return (
              <li key={id}>
                <button className={step === id ? 'step active' : done ? 'step done' : 'step'} aria-current={step === id ? 'step' : undefined}
                  disabled={i > 0 && !!nameError} title={i > 0 && nameError ? nameError : undefined} onClick={() => open(i)}>
                  <span className="step-mark">{done ? <Icon name="check" size={13} /> : i + 1}</span>{label}
                </button>
              </li>
            )
          })}
        </ol>
      ) : (
        <GlideTabs active={step} onSelect={setStep} tabs={([['overview', 'Overview'], ...steps] as [Step | 'overview', string][]).map(([id, label]) => ({
          id, label: <>{label}{id === 'modules' && vm.modules.length ? <span className="tab-count">{vm.modules.length}</span> : null}</>,
        }))} />
      )}

      {overview ? <MachineOverview name={vm.name} kind={ct ? 'container' : 'vm'} appliance={appliance} modules={effective} users={vm.users ?? []} user={vm.user} baseline={baseline}
        onModules={() => setStep('modules')} onUsers={() => setStep('network')} /> : <div className={blueprint && !review ? 'wizard with-blueprint' : 'wizard'}>
        <Card>
          {/* creating a machine ends on another page, so nothing may be typed into this one meanwhile */}
          <FormArea readOnly={!canWrite || (isNew && saving)}>
          {step === 'basics' && (
            <div className="form">
              {isNew && (
                <div className="field">
                  <span className="field-label" id="type-label">Type</span>
                  <div className="segmented" role="radiogroup" aria-labelledby="type-label">
                    <button type="button" role="radio" aria-checked={!ct} className={ct ? '' : 'active'} onClick={() => setType('vm')}>Virtual machine</button>
                    <button type="button" role="radio" aria-checked={ct} className={ct ? 'active' : ''} onClick={() => setType('container')}>Container (LXC)</button>
                  </div>
                  <span className="field-hint">{ct
                    ? 'Shares the kernel of the host, needs little memory. Cannot be changed later.'
                    : 'Has its own kernel. Cannot be changed later.'}</span>
                </div>
              )}
              <Field label="Name" hint={isNew ? nameError && vm.name ? nameError : 'Hostname and file name.' : allMachines ? 'To change it, use “Rename…” above.' : undefined}>
                <input value={vm.name} disabled={!isNew} placeholder="web01" autoFocus={isNew} aria-invalid={isNew && !!vm.name && !!nameError}
                  onChange={(e) => set({ name: e.target.value.toLowerCase() })} />
              </Field>
              <Field label="Description">
                <input value={vm.description} onChange={(e) => set({ description: e.target.value })} />
              </Field>
              {ct ? (
                <Field label="Template" hint={vm.imported ? 'Not used: this container was imported from Proxmox.' : exists
                  ? 'Another template replaces the container: all data on its disks is lost.'
                  : templates && !templates.ok ? `Proxmox did not list its templates: ${templates.error}`
                    : 'A system template of Proxmox, downloaded when needed.'}>
                  <select value={vm.image} disabled={!!vm.imported} onChange={(e) => set({ image: e.target.value })}>
                    {(templates?.templates ?? []).map((t) => <option key={t.id} value={t.id}>{t.id} ({t.version}{t.downloaded ? ', downloaded' : ''})</option>)}
                    {!templates?.templates.some((t) => t.id === vm.image) && <option value={vm.image}>{vm.image}{templates?.ok && !vm.imported ? ' (not offered by Proxmox)' : ''}</option>}
                  </select>
                </Field>
              ) : <Field label="Image" hint={vm.imported ? 'Not used: this VM was imported from Proxmox, not built from an image.' : exists
                ? 'Another image replaces the VM: all data on its disks is lost.'
                : noImage ? <>There is no image yet. Add one under <a href="#/images">Images</a> first.</>
                  : notBuilt ? BUILT_FIRST : undefined}>
                <select value={vm.image} disabled={!!vm.imported} onChange={(e) => pickImage(e.target.value)}>
                  {images.map((i) => (
                    <option key={i.id} value={i.id}>{i.name}{i.versions.length ? ` (template #${i.versions[0].vmid})` : ' (not built yet)'}</option>
                  ))}
                  {Object.entries(settings.templates).map(([k, t]) => <option key={`t:${k}`} value={k}>{t.label} (static #{t.vmid})</option>)}
                  {!images.some((i) => i.id === vm.image) && !(vm.image in settings.templates) && <option value={vm.image}>{vm.image ? `${vm.image} (unknown)` : '(no image yet)'}</option>}
                </select>
              </Field>}
              {vm.imported && (
                <label className="check"><input type="checkbox" checked={!!vm.appliance} onChange={(e) => set({ appliance: e.target.checked || null, ...(e.target.checked ? { modules: [] } : {}) })} />
                  <span>Appliance <span className="muted small">a finished system such as Home Assistant OS. Proxer never logs in to it: no modules, no updates</span></span></label>
              )}
              {appliance && !vm.imported && (
                <p className="muted small" role="note"><strong>An appliance:</strong> no login, modules or updates from Proxer. You set it up in its own web interface. <DocsLink to="appliances" /></p>
              )}

              {(vm.imported || appliance || vm.web) && (
                <Field label="Web interface" hint="Optional. The page of the machine links there; {address} stands for its IP address.">
                  <input className="mono" value={vm.web ?? ''} placeholder="https://{address}:8443" onChange={(e) => set({ web: e.target.value || null })} />
                </Field>
              )}

              <div className="field">
                <span className="field-label" id="size-label">Size</span>
                <div className="size-grid" role="radiogroup" aria-labelledby="size-label">
                  {sizesFor(vm).map((z) => (
                    <button key={z.id} type="button" role="radio" aria-checked={size?.id === z.id} className={size?.id === z.id ? 'size-card active' : 'size-card'}
                      onClick={() => { setCustomSize(false); set({ cores: z.cores, memory_mb: z.memory_mb, disk: { ...vm.disk, size_gb: diskOf(z) } }) }}>
                      <strong>{z.label}</strong>
                      <span className="muted small">{z.cores} vCPU · {gb(z.memory_mb)} · {diskOf(z) > z.disk_gb ? `keeps its ${diskOf(z)} GB disk` : `${z.disk_gb} GB disk`}</span>
                    </button>
                  ))}
                  <button type="button" role="radio" aria-checked={!size} className={!size ? 'size-card active' : 'size-card'} onClick={() => setCustomSize(true)}>
                    <strong>Custom</strong>
                    <span className="muted small">{size ? 'Set cores, memory and disk yourself' : `${vm.cores} vCPU · ${gb(vm.memory_mb)} · ${vm.disk.size_gb} GB disk`}</span>
                  </button>
                </div>
                {exists && <span className="field-hint">A disk only grows: less than {savedBoot} GB is refused. A smaller size keeps the disk.</span>}
              </div>
              {!size && (
                <>
                  <Slider label="CPU cores" value={vm.cores} min={1} max={32} unit="vCPU" onChange={(cores) => set({ cores })} />
                  <Slider label="Memory" value={vm.memory_mb} min={ct ? 128 : 512} max={65536} step={ct ? 128 : 512} unit="MB" onChange={(memory_mb) => set({ memory_mb })} />
                  <Slider label="Disk" value={vm.disk.size_gb} min={ct ? 2 : 8} max={1024} step={ct ? 1 : 8} unit="GB" onChange={(size_gb) => set({ disk: { ...vm.disk, size_gb } })} />
                </>
              )}
              <Field label="Storage" hint={exists
                ? vm.imported ? `Where the ${ct ? 'root' : 'boot'} disk is. Not applied: an imported ${noun} is never moved or replaced.`
                  : `Empty = stays where it is. Another storage replaces the ${noun}: all data on its disks is lost.`
                : `Default: ${settings.default_storage}`}>
                <input list="pve-storages" value={vm.disk.storage ?? ''} placeholder={settings.default_storage} onChange={(e) => set({ disk: { ...vm.disk, storage: e.target.value || null } })} />
              </Field>
              {ct && (
                <>
                  <div className="field">
                    <span className="field-label">Volumes</span>
                    <span className="field-hint">
                      Further disks, each mounted at one path such as /srv.{exists ? ' They only grow. One you remove here stays on the container.' : ''} <DocsLink to="volumes" />
                    </span>
                    <VolumesEditor volumes={options.volumes} onChange={(volumes) => setOptions({ volumes })} defaultStorage={settings.default_storage}
                      saved={exists ? savedVolumes : {}} />
                  </div>
                  <Field label="Swap (MB)" hint="On top of the memory. 0 = none.">
                    <input type="number" min={0} step={128} value={options.swap_mb} onChange={(e) => setOptions({ swap_mb: Number(e.target.value) })} />
                  </Field>
                  <label className="check"><input type="checkbox" checked={options.nesting} onChange={(e) => setOptions({ nesting: e.target.checked })} /> <span>Nesting <span className="muted small">needed by Docker and current systemd; counts after the next restart</span></span></label>
                </>
              )}
              {!ct && !vm.imported && !appliance && (
                <div className="field">
                  <span className="field-label">Data disks</span>
                  <span className="field-hint">
                    Set up on the guest by the module <a href="#/modules/disks">disks</a>, which the machine or the baseline needs.{exists ? ' Disks only grow. What you remove here stays with its data.' : ''} <DocsLink to="dataDisks" />
                  </span>
                  <NeedsModule id="disks" onInstalled={() => api.modules().then(setCatalog).catch(() => {})}>Data disks are partitioned, formatted and mounted on the guest by the module disks.</NeedsModule>
                  <DataDisksEditor disks={vm.disks ?? []} onChange={(disks) => set({ disks })} defaultStorage={settings.default_storage}
                    existing={exists ? savedDisks.length : 0} sizes={savedDisks} />
                </div>
              )}
              <div className="row gap">
                <Field label="Node" hint={exists
                  ? `Default: ${settings.default_node}. Another node replaces the ${noun}: all data on its disks is lost.`
                  : `Default: ${settings.default_node}`}>
                  <input value={vm.node ?? ''} placeholder={settings.default_node} onChange={(e) => set({ node: e.target.value || null })} />
                </Field>
                <Field label={ct ? 'Container ID' : 'VM ID'} hint={exists ? 'Fixed, because the machine exists on Proxmox.' : 'Empty = next free ID'}>
                  <input type="number" value={vm.vmid ?? ''} disabled={exists} onChange={(e) => set({ vmid: e.target.value ? Number(e.target.value) : null })} />
                </Field>
              </div>
              <Field label="Tags" hint="Comma separated. Proxmox shows them too.">
                <ListInput value={vm.tags} onChange={(tags) => set({ tags })} />
              </Field>
              {!vm.imported && (
                <Field label={`Backup before this ${noun} is replaced`} hint={vm.replace_backup ? 'Only for this machine.' : undefined}>
                  <select value={vm.replace_backup ?? ''} onChange={(e) => set({ replace_backup: (e.target.value || null) as VM['replace_backup'] })}>
                    <option value="">As in Settings ({BACKUP_RULES[settings.replace_backup].toLowerCase()})</option>
                    {(['block', 'warn', 'off'] as const).map((r) => <option key={r} value={r}>{BACKUP_RULES[r]}</option>)}
                  </select>
                </Field>
              )}
              <label className="check"><input type="checkbox" checked={vm.started} onChange={(e) => set({ started: e.target.checked })} /> Running</label>
              <label className="check"><input type="checkbox" checked={vm.on_boot} onChange={(e) => set({ on_boot: e.target.checked })} /> Start when the Proxmox host boots</label>
            </div>
          )}

          {step === 'network' && (
            <div className="form">
              <h2>Network</h2>
              <NetworkCards nets={vm.networks} bridges={bridges} defaultBridge={settings.default_bridge} container={ct} dhcpOnly={appliance && !vm.imported} onChange={(networks) => set({ networks })} />
              <Field label="Further DNS names" hint="Comma separated. “git” becomes git.<zone>; a full name works too. Needs a DNS connection.">
                <ListInput className="mono" value={vm.dns_names ?? []} placeholder="git, shop.lab.example" onChange={(dns_names) => set({ dns_names })} />
              </Field>
              {!appliance && <><h2 className="form-section">Users</h2>
              <UsersEditor value={vm.users} onChange={(users) => set({ users })} baseline={vm.baseline !== false ? baseline : null} name={vm.name} />
              <h2 className="form-section">Proxer’s login</h2>
              <ServiceLogin name={name ? vm.name : null} user={vm.user} script={!!vm.imported} />
              <Field label="SSH port" hint="Change it only after the ssh module made sshd listen there.">
                <input type="number" className="narrow" min={1} max={65535} value={vm.ssh_port ?? 22} onChange={(e) => set({ ssh_port: Number(e.target.value) || 22 })} />
              </Field>
              <Field label="Further SSH keys for this login" hint={`${settings.default_ssh_keys.length ? 'Empty = keys from Settings.' : 'Usually none: list people under Users.'}${ct ? ' Not changed on an existing container.' : ''}`}>
                <SshKeysInput value={vm.ssh_keys} onChange={(ssh_keys) => set({ ssh_keys })} />
              </Field></>}
            </div>
          )}

          {step === 'modules' && (
            <div className="form">
              <ModuleSelector name={vm.name} modules={vm.modules} getsBaseline={vm.baseline !== false} baseline={baseline} catalog={catalog} secretsSet={secretsSet}
                saved={name && canWrite ? vm.modules : undefined} dirty={dirty} fromApps={effective} onError={setError} onChange={set} />
              <label className="check"><input type="checkbox" checked={vm.guest_drift} onChange={(e) => set({ guest_drift: e.target.checked })} /> Check the modules on the guest during drift checks</label>
            </div>
          )}
          </FormArea>

          {review && (
            <div className="form">
              {!isNew && !dirty ? <SavedState name={vm.name} state={impactState === 'invalid' ? 'unknown' : impactState} impact={impact} /> : <>
              {isNew && <div>
                <h2>This will be created</h2>
                <p className="muted small review-note">Nothing is created before you roll out.</p>
                <WillCreate vm={vm} images={images} settings={settings} baseline={baseline} catalog={catalog} appliance={appliance} />
              </div>}
              <div>
                <h2>{isNew ? 'The plan from Proxmox' : 'What happens on Proxmox'}</h2>
                {!isNew && <p className="muted small review-note">The plan for the machine as edited here. Save before you roll out.</p>}
                {nameError && isNew ? <p className="warn-text">{nameError}</p>
                  : impactState === 'invalid' ? <p className="bad-text" role="alert">Fix this first, then the plan is read: {checked?.invalid}</p>
                  : impactState === 'unknown' ? <p className="warn-text">The plan could not be read from Proxmox: what happens there is unknown. {checkAgain}</p>
                    : impact && impactState === 'known' ? <PlanTable changes={changes} empty="Proxmox already matches this spec." />
                      : <p className="muted">Reading the plan from Proxmox…</p>}
              </div>
              {!isNew && <div>
                <h2>On the guest</h2>
                <p className="review-mods">
                  {baselineOn && baseline!.modules.map((b) => <span key={`b-${moduleKey(b)}`} className="chip">{moduleName(b)} <span className="muted">baseline</span></span>)}
                  {vm.modules.map((m) => <span key={moduleKey(m)} className="chip">{moduleName(m)}</span>)}
                  {appliance && <span className="muted">Nothing: you set an appliance up in its own interface.</span>}
                  {!appliance && !baselineOn && vm.modules.length === 0 && <span className="muted">No modules: the machine is created and left as the {source} made it.</span>}
                </p>
              </div>}
              </>}
              {blueprintCard}
            </div>
          )}
          <datalist id="pve-storages">{storages.map((x) => <option key={x} value={x} />)}</datalist>

          {isNew && canWrite && (
            <div className="wizard-foot">
              <button disabled={at === 0} onClick={() => open(at - 1)}>Back</button>
              <span className="grow" />
              {review ? (
                <>
                  <button disabled={saving || !!nameError} title="Save and commit the spec. Nothing happens on Proxmox until a rollout" onClick={() => save()}>Save only</button>
                  <button className="primary" disabled={saving || !!nameError} title="Save and commit the spec, then open the rollout page for this machine" onClick={() => save('rollout')}>{saving ? 'Saving…' : 'Save & review rollout'} <kbd>{MOD} ↵</kbd></button>
                </>
              ) : (
                <button className="primary" disabled={!!nameError} title={nameError ?? undefined} onClick={next}>Next: {steps[at + 1][1]} <kbd>{MOD} ↵</kbd></button>
              )}
            </div>
          )}
        </Card>

        <aside className="wizard-side" aria-label="Summary">
          <Card title={isNew ? 'Your machine' : 'This machine'}>
            <dl className="machine-summary">
              <dt>Name</dt><dd>{vm.name || <span className="muted">not named yet</span>}</dd>
              <dt>Type</dt><dd>{ct ? 'Container (LXC)' : 'Virtual machine'}</dd>
              <dt>{ct ? 'Template' : 'Image'}</dt><dd>{imageName}</dd>
              <dt>Size</dt><dd>{vm.cores} vCPU · {gb(vm.memory_mb)} · {vm.disk.size_gb} GB{sizeOf(vm) ? ` (${sizeOf(vm)!.label})` : ''}</dd>
              {(vm.disks ?? []).length > 0 && <><dt>Data disks</dt><dd>{(vm.disks ?? []).map((d, i) => <div key={i}>{describeDisk(d)}</div>)}</dd></>}
              {ct && options.volumes.length > 0 && <><dt>Volumes</dt><dd>{options.volumes.map((v, i) => <div key={i}>{describeVolume(v)}</div>)}</dd></>}
              <dt>Network</dt>
              <dd>
                {vm.networks.map((n, i) => (
                  <div key={i}>{n.mode === 'dhcp' ? 'DHCP' : <span className="mono">{n.address || 'no address yet'}</span>} on {n.bridge ?? settings.default_bridge}{n.vlan ? `, VLAN ${n.vlan}` : ''}</div>
                ))}
              </dd>
              {!appliance && <><dt>Access</dt><dd>{vm.user}, port {vm.ssh_port ?? 22}{vm.ssh_keys.length ? `, ${vm.ssh_keys.length} own key${vm.ssh_keys.length === 1 ? '' : 's'}` : ''}</dd></>}
              <dt>Modules</dt>
              <dd>{appliance ? 'none, it is an appliance' : vm.modules.length ? vm.modules.map(moduleName).join(', ') : 'none of its own'}{baselineOn ? ' + baseline' : ''}</dd>
              <dt>State</dt><dd>{vm.started ? 'running' : 'stopped'}{vm.on_boot ? ', starts with the host' : ''}</dd>
            </dl>
            {planNow && (impactState === 'invalid' ? <p className="bad-text small" role="status">Not checked yet: {checked?.invalid}</p>
              : impactState === 'unknown' ? isNew && <p className="muted small" role="status">Proxmox did not answer: whether the machine fits is unknown.</p>
              : impactState === 'known' ? <FitWarnings warnings={impact?.warnings} />
                : !!impact?.warnings?.length && <p className="muted small" role="status">Checking whether it fits…</p>)}
            {!review && (
              <button className="blueprint-btn" aria-pressed={blueprint} onClick={() => setBlueprint((b) => !b)}>
                <Icon name="code" />{blueprint ? 'Hide blueprint' : 'Show blueprint'} <kbd>B</kbd>
              </button>
            )}
          </Card>
          {name && <UsageCard kind="machine" id={name} refresh={impactTick} />}
          {blueprint && !review && blueprintCard}
        </aside>
      </div>}
    </>
  )
}

/**
 * The preview of a machine nobody is editing: one line on whether something is left to roll out. The plan itself is on
 * the Rollout page. When only this machine has open changes the bar on top of the page names them, so they are not
 * repeated here. `impact` tells what the open changes do not know: a machine that is not handed over, and drift.
 */
function SavedState({ name, state, impact }: { name: string; state: 'checking' | 'known' | 'unknown'; impact: PlanPreview | null }) {
  const open = useOpenChanges()
  const mine = open?.machines.find((m) => m.name === name)
  const alone = !!mine && open!.machines.length === 1
  const known = state === 'known' ? impact : null
  const broken = known?.changes.find((c) => c.kind === 'error')
  const [tone, text]: [Tone | 'none', string] =
    known?.unmanaged ? ['none', 'Proxer only reads this machine, so nothing is rolled out to it.']
      : broken ? ['bad', `The plan has an error: ${broken.note || 'see the Rollout page'}`]
      : mine ? ['busy', alone ? 'Saved, not rolled out yet. The bar at the top says what is open.' : `Saved, not rolled out yet: ${machineText(mine)}.`]
        : state === 'checking' ? ['none', 'Checking whether something is left to roll out…']
          : !open || state === 'unknown' ? ['none', 'Whether something is left to roll out is not known.']
            : known?.changes.length ? ['drift', 'What is saved was rolled out, but Proxmox differs from it now.']
              : ['ok', 'Nothing is left to roll out.']
  // the bar has the same button
  const way = !known?.unmanaged && (broken || !alone) && (mine || state !== 'checking')
  return (
    <div className="saved-state">
      <p role="status"><Led tone={tone} /><span>{text}</span></p>
      {way && <button onClick={() => go(`/rollout/${encodeURIComponent(name)}`)}>Open the rollout</button>}
    </div>
  )
}

/** The page before the machine is here: the real title and still placeholders the size of the form, or the error. */
function EditorLoading({ name, error, failed }: { name?: string; error: string | null; failed: boolean }) {
  return (
    <>
      <header className="page-head">
        <div>
          <a className="muted small" href="#/machines">← Machines</a>
          <div className="title-row">
            <h1>{name ?? 'New machine'}</h1>
            {!failed && <span className="page-facts" role="status">Loading…</span>}
          </div>
        </div>
        {!failed && <div className="row gap wrap" aria-hidden>{(name ? [150, 86, 138] : [80]).map((width) => <span key={width} className="skel skel-button" style={{ width }} />)}</div>}
      </header>
      <ErrorBox error={error} />
      {!failed && (
        <div className="editor-skeleton" aria-hidden>
          {name && <div className="stack-gap"><Card className="live-wait"><span className="skel skel-label" /></Card></div>}
          <div className="tabs">{STEPS.map(([id]) => <span key={id} className="skel skel-tab" />)}</div>
          <div className="wizard">
            <Card>
              <div className="form">
                {['', '', '', 'tall', '', 'tall', ''].map((size, i) => (
                  <div key={i} className="field"><span className="skel skel-label" /><span className={`skel skel-input ${size}`} /><span className="skel skel-hint" /></div>
                ))}
              </div>
            </Card>
            <aside className="wizard-side" aria-label="Summary"><Card><div className="skel skel-summary" /></Card></aside>
          </div>
        </div>
      )}
    </>
  )
}

/** Keys of the editor: Ctrl/Cmd+Enter goes on (a new machine: next step, then save; an existing one: save), B shows the blueprint. */
function EditorKeys({ onForward, onBlueprint }: { onForward: () => void; onBlueprint?: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (dialogOpen()) return
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); onForward(); return }
      const typing = e.target instanceof HTMLElement && e.target.closest('input, textarea, select, [contenteditable]') !== null
      if (!typing && !e.ctrlKey && !e.metaKey && !e.altKey && (e.key === 'b' || e.key === 'B') && onBlueprint) { e.preventDefault(); onBlueprint() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  return null
}

function Slider({ label, value, min, max, step = 1, unit, onChange }: { label: string; value: number; min: number; max: number; step?: number; unit: string; onChange: (n: number) => void }) {
  return (
    <Field label={label}>
      <div className="row gap center">
        <input type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} />
        <input className="num" type="number" min={min} value={value} onChange={(e) => onChange(Number(e.target.value))} />
        <span className="muted small">{unit}</span>
      </div>
    </Field>
  )
}


const NIC_ROLE = (i: number) => (i === 0 ? 'primary: default route, Proxer connects here' : 'extra card')

/** The machine's network cards: net0 … net7. Order matters: card N is netN on Proxmox (and its MAC stays with the slot). */
function NetworkCards({ nets, bridges, defaultBridge, container, dhcpOnly, onChange }: { nets: Network[]; bridges: string[]; defaultBridge: string; container: boolean; dhcpOnly?: boolean; onChange: (n: Network[]) => void }) {
  const put = (i: number, patch: Partial<Network>) => onChange(nets.map((n, j) => (j === i ? { ...n, ...patch } : n)))
  const move = (i: number, d: number) => {
    const j = i + d
    if (j < 0 || j >= nets.length) return
    const out = [...nets];
    [out[i], out[j]] = [out[j], out[i]]
    onChange(out)
  }
  const bridgeOptions = Array.from(new Set([defaultBridge, ...bridges]))
  return (
    <div className="form nic-list">
      {nets.map((n, i) => (
        <div key={i} className="nic-card">
          <div className="row between center">
            <div><strong className="mono">net{i}</strong> <span className="muted small">{NIC_ROLE(i)}</span></div>
            <div className="row gap">
              <button className="small" title="Move up" aria-label={`Move net${i} up`} disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
              <button className="small" title="Move down" aria-label={`Move net${i} down`} disabled={i === nets.length - 1} onClick={() => move(i, 1)}>↓</button>
              <button className="small danger" title="Remove this card" disabled={nets.length === 1} onClick={() => onChange(nets.filter((_, j) => j !== i))}>Remove</button>
            </div>
          </div>
          <div className="row gap">
            <Field label="Bridge" hint={`Default: ${defaultBridge}`}>
              <select value={n.bridge ?? ''} onChange={(e) => put(i, { bridge: e.target.value || null })}>
                <option value="">{defaultBridge} (default)</option>
                {bridgeOptions.filter((b) => b && b !== defaultBridge).map((b) => <option key={b} value={b}>{b}</option>)}
                {n.bridge && !bridgeOptions.includes(n.bridge) && <option value={n.bridge}>{n.bridge} (not on the node)</option>}
              </select>
            </Field>
            <Field label="VLAN tag">
              <input type="number" min={1} max={4094} value={n.vlan ?? ''} onChange={(e) => put(i, { vlan: e.target.value ? Number(e.target.value) : null })} />
            </Field>
          </div>
          {dhcpOnly ? <p className="muted small">The address comes from DHCP. For a fixed one, reserve it in your router.</p> : <div className="segmented">
            {(['dhcp', 'static'] as const).map((m) => (
              <button key={m} className={n.mode === m ? 'active' : ''}
                // switching to DHCP drops the hidden static values, so they cannot block saving
                onClick={() => put(i, m === 'dhcp' ? { mode: m, address: null, gateway: null } : { mode: m })}>{m === 'dhcp' ? 'DHCP' : 'Static IP'}</button>
            ))}
          </div>}
          {n.mode === 'static' && <SubnetPick nets={nets} index={i} onPick={(patch) => put(i, patch)} />}
          {n.mode === 'static' && (
            <div className="row gap">
              <Field label="Address (CIDR)"><input className="mono" value={n.address ?? ''} placeholder={i === 0 ? '192.168.1.50/24' : '10.10.0.1/24'} onChange={(e) => put(i, { address: e.target.value || null })} /></Field>
              <Field label="Gateway" hint={i === 0 ? 'The address of your router, not of this machine' : 'Usually empty: only the first card gets the default route.'}>
                <input className="mono" value={n.gateway ?? ''} placeholder={i === 0 ? '192.168.1.1' : ''} onChange={(e) => put(i, { gateway: e.target.value || null })} />
              </Field>
            </div>
          )}
          <details className="small">
            <summary className="muted">Advanced</summary>
            <div className="row gap">
              <Field label="MAC address" hint="Empty = keep the one Proxmox generated">
                <input className="mono" value={n.mac ?? ''} placeholder="BC:24:11:…" onChange={(e) => put(i, { mac: e.target.value || null })} />
              </Field>
              <Field label="Proxmox firewall">
                <select value={n.firewall == null ? '' : n.firewall ? 'on' : 'off'} onChange={(e) => put(i, { firewall: e.target.value === '' ? null : e.target.value === 'on' })}>
                  <option value="">leave as it is</option><option value="on">on</option><option value="off">off</option>
                </select>
              </Field>
            </div>
          </details>
        </div>
      ))}
      <div className="row gap center">
        <button disabled={nets.length >= MAX_NICS} onClick={() => onChange([...nets, { bridge: bridges.find((b) => b !== defaultBridge) ?? null, mode: dhcpOnly ? 'dhcp' : 'static' }])}>Add network card</button>
        <span className="muted small">{nets.length} of {MAX_NICS}. A router needs two: net0 to your network, net1 to an internal bridge (module Router).</span>
      </div>
      {nets[0]?.mode === 'dhcp' && <p className="muted small">With DHCP on net0 the address is read from {container ? 'Proxmox once the container runs.' : 'the QEMU guest agent after the rollout, so the template needs the agent installed.'}</p>}
    </div>
  )
}
