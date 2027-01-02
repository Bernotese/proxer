import { OsLogo } from '../components/looks'
import { ask } from '../components/Confirm'
import DocsLink from '../components/DocsLink'
import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Badge, Card, CodeBlock, Empty, ErrorBox, Field, Led, ListInput, Modal, ReadOnlyNote } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import { useRole } from '../me'
import DiffView from '../components/DiffView'
import { HubStateBadge, HubUpdateBadge } from '../components/HubBits'
import { sourceLabel } from '../hub'
import type { HubCatalog, HubImage, HubImageDetail, Image, ImageFile, ImageOut, Module, VMOut } from '../types'
import RowMenu from '../components/RowMenu'
import { plural } from '../hub'
import { machineHref } from '../machines'
import { HubSources } from './Hub'
import { describeCron } from './jobUtils'

const blank = (): Image => ({ id: '', name: '', url: '', checksum_url: '', os: 'ubuntu', packages: ['qemu-guest-agent'], upgrade: true, schedule: '' })
const ID_RE = /^[a-z0-9]([a-z0-9.-]{0,40}[a-z0-9])?$/

type Tab = 'source' | 'build' | 'customize' | 'machines' | 'preview'
const TABS: [Tab, string][] = [['source', 'Source'], ['build', 'Build VM'], ['customize', 'Customise'], ['machines', 'New machines'], ['preview', 'cloud-init']]

/** An appliance is taken as it is: nothing to customise and no cloud-init. */
const tabsFor = (img: Image) => (img.appliance ? TABS.filter(([t]) => t !== 'customize' && t !== 'preview') : TABS)

/** What the API wants: empty strings as null, the read-only fields gone. */
function clean(img: Image): Image {
  const { versions: _v, added: _a, ...rest } = img as Image & { versions?: unknown; added?: unknown }
  return {
    ...rest, schedule: rest.schedule || null, checksum_url: rest.checksum_url || null, checksum: rest.checksum || null,
    node: rest.node || null, storage: rest.storage || null, timezone: rest.timezone || null, locale: rest.locale || null, web: rest.web || null,
  }
}

/** Short facts about the customisation, for the card. */
function custom(img: Image): string[] {
  const out: string[] = []
  if (img.appliance) out.push('Appliance')
  if (img.bios === 'ovmf') out.push('UEFI')
  if (img.machine === 'pc') out.push('i440fx')
  if (!img.appliance && ((img.cores ?? 2) !== 2 || (img.memory_mb ?? 2048) !== 2048)) out.push(`build ${img.cores ?? 2} vCPU / ${((img.memory_mb ?? 2048) / 1024).toFixed(1).replace('.0', '')} GB`)
  if (img.timezone) out.push(img.timezone)
  if (img.locale) out.push(img.locale)
  if (img.commands?.length) out.push(`${img.commands.length} command${img.commands.length > 1 ? 's' : ''}`)
  if (img.files?.length) out.push(`${img.files.length} file${img.files.length > 1 ? 's' : ''}`)
  if (img.remove_packages?.length) out.push(`removes ${img.remove_packages.join(', ')}`)
  if (img.cloud_config && Object.keys(img.cloud_config).length) out.push('extra cloud-config')
  return out
}

/** The machines an image is for. A long list is behind its number. */
function UsedBy({ names }: { names: string[] }) {
  if (!names.length) return <>no machine</>
  const links = names.map((n, i) => <span key={n}>{i > 0 && ', '}<a href={machineHref(n)}>{n}</a></span>)
  return names.length <= 4 ? <>{links}</> : <details className="img-used"><summary>{plural(names.length, 'machine')}</summary>{links}</details>
}

/** The element id of an image's card. */
const cardId = (id: string) => `image-${id}`

/** `focus`: the image the address names (#/images/<id>, a hit of the search); its card is scrolled to and marked. */
export default function Images({ focus }: { focus?: string }) {
  const { canWrite, role } = useRole()
  const [images, setImages] = useState(() => seen<{ images: ImageOut[] }>('/api/images')?.images ?? null)
  const [pveError, setPveError] = useState(() => seen<{ error: string | null }>('/api/images')?.error ?? null)
  const [fresh, setFresh] = useState(false)  // an editor starts from what is in the workspace now, never from the last answer
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<Image | null>(null)
  const [isNew, setIsNew] = useState(false)
  const [catalogOpen, setCatalogOpen] = useState(false)
  const [vms, setVms] = useState(() => seen<VMOut[]>('/api/vms') ?? [])
  const [hub, setHub] = useState(() => seen<HubCatalog>('/api/hub'))
  const [updating, setUpdating] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)

  const load = () => {
    api.images().then((r) => { setImages(r.images); setPveError(r.error); setFresh(true) }).catch((e) => setError(e.message))
    api.vms().then(setVms).catch(() => {})
    // only for the name of a hub in "from …": the label and the update hint come with each image (`hub`)
    api.hub().then(setHub).catch(() => setHub(null))
  }
  useEffect(() => { load() }, [])
  const usedBy = (id: string) => vms.filter(({ vm }) => vm.image === id).map(({ vm }) => vm.name)
  const ids = new Set((images ?? []).map((i) => i.id))
  // the image from the address: once the list is there, bring its card into view and put the focus on it
  const loaded = images !== null
  const found = !!focus && ids.has(focus)
  useEffect(() => {
    if (!loaded || !focus || !found) return
    const card = document.getElementById(cardId(focus))
    card?.scrollIntoView?.({ block: 'center' })
    card?.focus({ preventScroll: true })
  }, [loaded, focus, found])

  const build = async (id: string) => {
    try { const j = await api.startJob('image-build', id); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }
  const remove = async (id: string) => {
    const users = usedBy(id)
    if (users.length) { setError(`Image ${id} is used by ${users.join(', ')}. Move those machines to another image first.`); return }
    if (!await ask(`Remove image ${id} from the spec? Templates already built stay on Proxmox.`, { action: 'Remove', danger: true })) return
    try { await api.deleteImage(id); load() } catch (e) { setError((e as Error).message) }
  }
  const startNew = (from?: Image, suffix = '') => {
    if (!from) { setEditing(blank()); setIsNew(true); return }
    let id = `${from.id}${suffix}`
    for (let n = 2; ids.has(id); n++) id = `${from.id}${suffix}${suffix ? n : `-${n}`}`
    setEditing({ ...clean(from), id, name: suffix ? `${from.name} (copy)` : from.name }); setIsNew(true)
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Images</h1>
          <p>Operating systems for new machines, built into templates on Proxmox. <DocsLink to="images" /></p>
        </div>
        {canWrite ? (
          <div className="row gap">
            <button onClick={() => setCatalogOpen(true)}><Icon name="cloud" />From the hub</button>
            <button className="primary" onClick={() => startNew()}><Icon name="plus" />Own image</button>
          </div>
        ) : <ReadOnlyNote role={role} />}
      </header>
      <ErrorBox error={error} />
      {note && <p className="status-line ok-text" role="status"><Led tone="ok" />{note}</p>}
      {pveError && <p className="status-line warn-text"><Led tone="warn" />Proxmox unavailable, built templates are not shown: {pveError}</p>}
      {loaded && focus && !found && (
        <p className="status-line warn-text" role="status"><Led tone="warn" />There is no image <code>{focus}</code>. It may have been removed or renamed.
          <a className="text-link" href="#/images">Show all images</a></p>
      )}
      {images && images.length === 0 && (
        <Card>
          <Empty title="No images yet" action={canWrite ? <button className="primary" onClick={() => setCatalogOpen(true)}><Icon name="cloud" />Pick one from the hub</button> : undefined}>
            Every new VM starts from an image, such as Debian or Ubuntu.
          </Empty>
        </Card>
      )}
      <div className="stack">
        {images?.map((img) => { const h = img.hub; return (
          <Card key={img.id} id={cardId(img.id)} tabIndex={img.id === focus ? -1 : undefined} className={img.id === focus ? 'img-card img-target' : 'img-card'} title={<><Led tone={img.versions.length ? 'ok' : 'none'} label={img.versions.length ? 'built' : pveError ? 'unknown, Proxmox unavailable' : 'not built yet'} /><OsLogo image={img.id} />{img.name || img.id}
            {h && <HubStateBadge state={h.state} what="image" />}{h?.update && <HubUpdateBadge version={h.update} />}</>} actions={canWrite &&
            <>
              {h?.update && <button onClick={() => setUpdating(img.id)} title="Shows what changes in the definition before anything is written"><Icon name="download" />Update to {h.update}…</button>}
              <button title="Replaces the template once the new one is ready. Machines made from it are not touched" onClick={() => build(img.id)}><Icon name="play" />Build now</button>
              <button disabled={!fresh} onClick={() => { setEditing(clean(img)); setIsNew(false) }}><Icon name="edit" />Edit</button>
              <RowMenu of={img.name || img.id} entries={[
                { label: 'Duplicate', icon: 'copy', note: 'A new image with these settings.', disabled: !fresh, onPick: () => startNew(img, '-custom') },
                { label: 'Remove…', icon: 'trash', note: 'Templates already built stay on Proxmox.', onPick: () => remove(img.id) }]} />
            </>
          }>
            {img.description && <p className="muted small img-desc">{img.description}</p>}
            <dl className="img-facts">
              <div><dt>ID</dt><dd>{img.id}</dd></div>
              {h && h.state !== 'own' && h.version && <div><dt>Hub version</dt><dd>{h.version} <span className="muted">from {sourceLabel(h.source, hub?.sources)}</span></dd></div>}
              <div><dt>OS</dt><dd>{img.os}</dd></div>
              <div><dt>Rebuild</dt><dd title={img.schedule ?? undefined}>{img.schedule ? describeCron(img.schedule) : 'manual only'}</dd></div>
              {img.appliance ? <div><dt>Configuration</dt><dd>none by Proxer, in its own web interface</dd></div>
                : <div><dt>Packages baked in</dt><dd>{img.packages.join(', ') || 'none'}</dd></div>}
              {(img.node || img.storage) && <div><dt>Placement</dt><dd>{img.node ?? 'default node'} / {img.storage ?? 'default storage'}</dd></div>}
              <div><dt>Used by</dt><dd><UsedBy names={usedBy(img.id)} /></dd></div>
            </dl>
            {custom(img).length > 0 && <div className="chips">{custom(img).map((c) => <span key={c} className="chip">{c}</span>)}{img.tags?.map((t) => <span key={t} className="chip tag">{t}</span>)}</div>}
            <div className="img-url" title="Image URL">{img.url}</div>
            {img.versions.length === 0
              ? <p className="muted small">{pveError ? 'Whether it is built is unknown while Proxmox is unavailable.' : 'Not built yet. The first rollout of a machine that needs it builds it.'}</p>
              : (
                <ol className="versions" aria-label="Built template">
                  {img.versions.map((v, i) => (
                    <li key={v.vmid} className={i === 0 ? 'current' : ''}>
                      <Led tone={i === 0 ? 'ok' : 'off'} />
                      <code>{v.name}</code>
                      <span className="muted mono">#{v.vmid} on {v.node}</span>
                      {i === 0 ? <Badge tone="ok">used for new machines</Badge> : <span className="muted small" title="Left from an earlier build; the next build removes it">old, removed by the next build</span>}
                    </li>
                  ))}
                </ol>
              )}
          </Card>
        ) })}
      </div>
      {catalogOpen && <Catalog onClose={() => setCatalogOpen(false)}
        onAdded={(msg) => { setCatalogOpen(false); setNote(msg); load() }}
        onUpdate={(id) => { setCatalogOpen(false); setUpdating(id) }}
        onCopy={(c) => { setCatalogOpen(false); startNew({ ...blank(), ...c }, '-custom') }} />}
      {updating && <ImageUpdateDialog id={updating} onClose={() => setUpdating(null)} onDone={(msg) => { setUpdating(null); setNote(msg); load() }} />}
      {editing && <ImageEditor image={editing} isNew={isNew} taken={ids} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load() }} />}
    </>
  )
}

/** The hub's images: add one as it is, start an own image from it, or update the one in the workspace. */
function Catalog({ onClose, onAdded, onUpdate, onCopy }: {
  onClose: () => void; onAdded: (message: string) => void; onUpdate: (id: string) => void; onCopy: (img: Image) => void
}) {
  const [hub, setHub] = useState<HubCatalog | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  useEffect(() => { api.hub().then(setHub).catch((e) => setError(e.message)) }, [])
  const add = async (c: HubImage) => {
    setBusy(c.id); setError(null)
    try { const r = await api.hubAddImage(c.id); onAdded(`Added ${c.name} (version ${r.version}). You can create machines from it now; the first rollout builds it.`) }
    catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  return (
    <Modal title="Images in the hub" onClose={onClose} className="wide">
      <ErrorBox error={error} />
      {!hub && !error && <p className="muted">Reading the hub…</p>}
      {hub && <>
        <HubSources hub={hub} />
        <p className="muted small">Add one as it is, or start your own image from it.</p>
        {!hub.images.length && <p className="muted">The hub has no images.</p>}
        <div className="catalog-grid">
          {hub.images.map((c) => (
            <div key={c.id} className="catalog-item">
              <div className="row between center"><strong>{c.name}</strong><span className="chip">{c.os}</span></div>
              {c.description && <div className="muted small">{c.description}</div>}
              <code className="small muted break">{c.image.url}</code>
              <div className="row gap center wrap small">
                <span className="mono muted" title="Version of the definition in the hub">{c.version}</span>
                {c.installed && <><HubStateBadge state={c.installed.state} what="image" /><span className="muted">{c.installed.version} in the workspace</span></>}
                {c.update && <HubUpdateBadge version={c.update} />}
                {!c.compatible && <Badge tone="warn">needs Proxer {c.min_proxer}</Badge>}
              </div>
              <div className="row gap wrap" style={{ marginTop: 'auto' }}>
                {c.update ? <button onClick={() => onUpdate(c.id)}>Update to {c.update}…</button>
                  : <button className="primary" disabled={!!c.installed || !c.compatible || busy !== null} onClick={() => add(c)}>{c.installed ? 'Added' : busy === c.id ? 'Adding…' : 'Add'}</button>}
                <button onClick={() => onCopy({ ...c.image, id: c.image.id || c.id })}>Customise a copy</button>
              </div>
            </div>
          ))}
        </div>
      </>}
    </Modal>
  )
}

/** The diff of an image's definition before the hub's version is taken; a changed image asks which one to keep. */
export function ImageUpdateDialog({ id, onClose, onDone }: { id: string; onClose: () => void; onDone: (message: string) => void }) {
  const [d, setD] = useState<HubImageDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [mode, setMode] = useState<'replace' | 'keep' | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { api.hubImage(id).then(setD).catch((e) => setError(e.message)) }, [id])
  const modified = d?.installed?.state === 'modified'
  const run = async () => {
    setBusy(true); setError(null)
    try {
      const r = await api.hubUpdateImage(id, modified && mode ? mode : undefined)
      onDone(mode === 'keep' ? `Kept your ${id}; it now counts as version ${r.version}.` : `${id} is now version ${r.version}. Rebuild it to get a template from the new definition.`)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Modal title={d ? `Update ${d.image.name || id} to ${d.version}` : `Update ${id}`} onClose={onClose} className="wide">
      <ErrorBox error={error} />
      {!d && !error && <p className="muted">Reading the hub…</p>}
      {d && <>
        <p className="muted small">From <code>images/{id}.yaml</code> in the workspace{d.installed ? ` (version ${d.installed.version})` : ''} to the hub's version {d.version}. Node, storage and rebuild schedule stay yours. The template changes with the next build.</p>
        {d.diff ? <DiffView diff={d.diff} legend={['in the workspace', `hub ${d.version}`]} /> : <p className="muted">The definition in the workspace equals the hub's.</p>}
        {modified && (
          <fieldset className="hub-choice">
            <legend>You changed this image. What should happen to your version?</legend>
            <label className="check"><input type="radio" name="hub-image-mode" checked={mode === 'replace'} onChange={() => setMode('replace')} />
              <span><strong>Take the new version</strong> <span className="muted small">The definition becomes the hub's {d.version}. Your changes are dropped (they stay in the git history).</span></span></label>
            <label className="check"><input type="radio" name="hub-image-mode" checked={mode === 'keep'} onChange={() => setMode('keep')} />
              <span><strong>Keep mine</strong> <span className="muted small">The file stays as it is and only counts as {d.version} from now on, so this hint goes away.</span></span></label>
          </fieldset>
        )}
        <div className="row gap modal-foot">
          <span className="grow" />
          <button onClick={onClose}>Cancel</button>
          <button className="primary" disabled={busy || !d.update || (modified && !mode)} onClick={run}>{busy ? 'Working…' : modified && mode === 'keep' ? `Keep mine, mark as ${d.version}` : `Update to ${d.version}`}</button>
        </div>
      </>}
    </Modal>
  )
}

function ImageEditor({ image, isNew, taken, onClose, onSaved }: { image: Image; isNew: boolean; taken: Set<string>; onClose: () => void; onSaved: () => void }) {
  const [img, setImg] = useState<Image>(image)
  const [tab, setTab] = useState<Tab>('source')
  const [error, setError] = useState<string | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [modules, setModules] = useState<Module[]>([])
  const [cloudText, setCloudText] = useState(() => img.cloud_config && Object.keys(img.cloud_config).length ? JSON.stringify(img.cloud_config, null, 2) : '')
  const [cloudError, setCloudError] = useState<string | null>(null)
  useEffect(() => { api.modules().then(setModules).catch(() => {}) }, [])
  const set = (patch: Partial<Image>) => setImg((e) => ({ ...e, ...patch }))
  const d = img.vm_defaults ?? { modules: [] }
  const setD = (patch: Partial<NonNullable<Image['vm_defaults']>>) => set({ vm_defaults: { ...d, ...patch } })
  const files = img.files ?? []
  const setFile = (i: number, patch: Partial<ImageFile>) => set({ files: files.map((f, j) => (j === i ? { ...f, ...patch } : f)) })

  const body = (): Image | null => {
    let cloud: Record<string, unknown> = {}
    if (cloudText.trim()) {
      try {
        const v = JSON.parse(cloudText)
        if (typeof v !== 'object' || Array.isArray(v) || v === null) throw new Error('an object')
        cloud = v
        setCloudError(null)
      } catch { setCloudError('Extra cloud-config must be a JSON object, e.g. {"ntp": {"enabled": true}}'); setTab('customize'); return null }
    }
    return clean({ ...img, cloud_config: cloud })
  }
  const openTab = (t: Tab) => {
    setTab(t)
    if (t !== 'preview') return
    const b = body()
    if (!b) return
    setPreview(null); setPreviewError(null)
    api.imagePreview({ ...b, id: b.id || 'new-image', name: b.name || 'new', url: b.url || 'https://example.org/x.img' })
      .then((r) => setPreview(r.vendor_data)).catch((e) => setPreviewError(e.message))
  }
  const save = async () => {
    const b = body()
    if (!b) return
    setError(null)
    try { await api.saveImage(b); onSaved() } catch (e) { setError((e as Error).message) }
  }
  const idError = isNew && img.id && (!ID_RE.test(img.id) ? 'Lowercase letters, digits, dots and dashes.' : taken.has(img.id) ? 'An image with this ID exists.' : null)

  return (
    <Modal title={isNew ? 'New image' : `Edit ${img.id}`} onClose={onClose} className="wide">
      <ErrorBox error={error} />
      <div className="tabs">
        {tabsFor(img).map(([t, l]) => <button key={t} className={tab === t ? 'tab active' : 'tab'} onClick={() => openTab(t)}>{l}</button>)}
      </div>
      <div className="form">
        {tab === 'source' && (
          <>
            <div className="row gap">
              <Field label="ID" hint={idError || 'Used by machines as image: …'}><input className="mono" value={img.id} disabled={!isNew} placeholder="ubuntu-24.04-docker" onChange={(e) => set({ id: e.target.value.toLowerCase() })} /></Field>
              <Field label="Name"><input value={img.name} placeholder="Ubuntu 24.04 with Docker" onChange={(e) => set({ name: e.target.value })} /></Field>
              <Field label="OS">
                <select value={img.os} onChange={(e) => set({ os: e.target.value as Image['os'] })}>
                  <option value="ubuntu">Ubuntu</option><option value="debian">Debian</option><option value="other">Other</option>
                </select>
              </Field>
            </div>
            <Field label="Description" hint="Shown here and in the template's notes on Proxmox."><input value={img.description ?? ''} onChange={(e) => set({ description: e.target.value })} /></Field>
            <Field label="Image URL" hint="A cloud image (qcow2, .img or .qcow2.xz), https only"><input className="mono" value={img.url} onChange={(e) => set({ url: e.target.value })} /></Field>
            <Field label="Checksum file URL" hint="SHA256SUMS or SHA512SUMS next to the image"><input className="mono" value={img.checksum_url ?? ''} onChange={(e) => set({ checksum_url: e.target.value })} /></Field>
            <Field label="…or fixed checksum" hint="sha256:<hex>"><input className="mono" value={img.checksum ?? ''} onChange={(e) => set({ checksum: e.target.value })} /></Field>
            <label className="check"><input type="checkbox" checked={!!img.appliance} onChange={(e) => {
              if (!e.target.checked) { set({ appliance: false, packages: ['qemu-guest-agent'], upgrade: true }); return }
              setCloudText(''); setCloudError(null)
              set({ appliance: true, timezone: null, locale: null, remove_packages: [], files: [], commands: [], cloud_config: {}, vm_defaults: { ...d, modules: [] } })
            }} /> <span>Appliance <span className="muted small">a finished system such as Home Assistant OS. Its machines get no login, modules or updates from Proxer</span></span></label>
            <Field label="Web interface" hint="Optional. The page of a machine then links to it."><input className="mono" value={img.web ?? ''} placeholder="http://{address}:8123" onChange={(e) => set({ web: e.target.value })} /></Field>
            <div className="row gap">
              <Field label="Rebuild schedule (cron)" hint="e.g. 0 4 * * 0 = Sundays 04:00. Empty = manual only."><input className="mono" value={img.schedule ?? ''} onChange={(e) => set({ schedule: e.target.value })} /></Field>
            </div>
          </>
        )}
        {tab === 'build' && (
          <>
            <p className="muted small">{img.appliance ? 'The template is made without a first boot.' : 'The VM that boots once to build the template.'} Machines keep its machine type and firmware, not its size.</p>
            {!img.appliance && <div className="row gap">
              <Field label="vCPUs"><input type="number" min={1} max={64} value={img.cores ?? 2} onChange={(e) => set({ cores: Number(e.target.value) })} /></Field>
              <Field label="Memory (MB)"><input type="number" min={512} step={512} value={img.memory_mb ?? 2048} onChange={(e) => set({ memory_mb: Number(e.target.value) })} /></Field>
              <Field label="Build disk (GB)" hint="Room for the first upgrade. VMs grow it further."><input type="number" min={2} max={1024} value={img.build_disk_gb ?? 6} onChange={(e) => set({ build_disk_gb: Number(e.target.value) })} /></Field>
            </div>}
            <div className="row gap">
              <Field label="CPU type" hint="x86-64-v2-AES works everywhere; host is fastest but ties VMs to this CPU."><input className="mono" value={img.cpu ?? 'x86-64-v2-AES'} onChange={(e) => set({ cpu: e.target.value })} /></Field>
              <Field label="Machine">
                <select value={img.machine ?? 'q35'} onChange={(e) => set({ machine: e.target.value as Image['machine'] })}><option value="q35">q35 (modern)</option><option value="pc">i440fx (legacy)</option></select>
              </Field>
              <Field label="Firmware" hint="UEFI adds an EFI disk to the template.">
                <select value={img.bios ?? 'seabios'} onChange={(e) => set({ bios: e.target.value as Image['bios'] })}><option value="seabios">BIOS (SeaBIOS)</option><option value="ovmf">UEFI (OVMF)</option></select>
              </Field>
            </div>
            <div className="row gap">
              <Field label="Build on node" hint="Empty = the default node from Settings"><input value={img.node ?? ''} placeholder="default node" onChange={(e) => set({ node: e.target.value })} /></Field>
              <Field label="Template storage" hint="Empty = the default storage from Settings"><input value={img.storage ?? ''} placeholder="default storage" onChange={(e) => set({ storage: e.target.value })} /></Field>
            </div>
            <Field label="Extra Proxmox tags" hint="Comma separated, on every template of this image"><ListInput value={img.tags ?? []} onChange={(tags) => set({ tags })} /></Field>
          </>
        )}
        {tab === 'customize' && (
          <>
            <div className="row gap">
              <Field label="Timezone" hint="e.g. Europe/Berlin"><input className="mono" value={img.timezone ?? ''} placeholder="UTC" onChange={(e) => set({ timezone: e.target.value })} /></Field>
              <Field label="Locale" hint="e.g. de_DE.UTF-8"><input className="mono" value={img.locale ?? ''} placeholder="C.UTF-8" onChange={(e) => set({ locale: e.target.value })} /></Field>
            </div>
            <label className="check"><input type="checkbox" checked={img.upgrade} onChange={(e) => set({ upgrade: e.target.checked })} /> Upgrade all packages during the build</label>
            <Field label="Packages baked in" hint="Comma separated. Keep qemu-guest-agent so DHCP machines report their address.">
              <ListInput value={img.packages} onChange={(packages) => set({ packages })} />
            </Field>
            <Field label="Packages to remove" hint="e.g. snapd, unattended-upgrades"><ListInput value={img.remove_packages ?? []} onChange={(remove_packages) => set({ remove_packages })} /></Field>
            <Field label="Commands" hint="One per line, run as root after the packages. A failing command fails the build.">
              <ListInput className="mono" rows={5} value={img.commands ?? []} placeholder={'curl -fsSL https://get.docker.com | sh\nsystemctl disable --now motd-news.timer'} onChange={(commands) => set({ commands })} />
            </Field>
            <div>
              <div className="row between center"><span className="field-label">Files</span>
                <button onClick={() => set({ files: [...files, { path: '/etc/', content: '', mode: '0644', owner: 'root:root' }] })}><Icon name="plus" />File</button></div>
              {files.length === 0 && <p className="muted small">Files written into the template, e.g. a config or a CA certificate.</p>}
              {files.map((f, i) => (
                <div key={i} className="img-file">
                  <div className="row gap">
                    <input className="mono grow" value={f.path} placeholder="/etc/example.conf" aria-label="Path" onChange={(e) => setFile(i, { path: e.target.value })} />
                    <input className="mono num" value={f.mode} aria-label="Mode" title="Mode" onChange={(e) => setFile(i, { mode: e.target.value })} />
                    <input className="mono" style={{ width: 130 }} value={f.owner} aria-label="Owner" title="Owner" onChange={(e) => setFile(i, { owner: e.target.value })} />
                    <button className="icon-btn" aria-label="Remove file" onClick={() => set({ files: files.filter((_, j) => j !== i) })}><Icon name="trash" /></button>
                  </div>
                  <textarea className="mono" rows={4} value={f.content} spellCheck={false} aria-label={`Content of ${f.path}`} onChange={(e) => setFile(i, { content: e.target.value })} />
                </div>
              ))}
            </div>
            <Field label="Extra cloud-config (JSON)" hint={cloudError ?? 'Further cloud-init keys. runcmd, packages and write_files are added to the ones above.'}>
              <textarea className="mono" rows={5} value={cloudText} spellCheck={false} placeholder='{"ntp": {"enabled": true}}' onChange={(e) => setCloudText(e.target.value)} />
            </Field>
          </>
        )}
        {tab === 'machines' && (
          <>
            <p className="muted small">What a new machine with this image starts with. Each can change it.</p>
            <div className="row gap">
              <Field label="vCPUs"><input type="number" min={1} value={d.cores ?? ''} placeholder="2" onChange={(e) => setD({ cores: e.target.value ? Number(e.target.value) : null })} /></Field>
              <Field label="Memory (MB)"><input type="number" min={128} step={512} value={d.memory_mb ?? ''} placeholder="2048" onChange={(e) => setD({ memory_mb: e.target.value ? Number(e.target.value) : null })} /></Field>
              <Field label="Disk (GB)"><input type="number" min={1} value={d.disk_gb ?? ''} placeholder="32" onChange={(e) => setD({ disk_gb: e.target.value ? Number(e.target.value) : null })} /></Field>
            </div>
            {!img.appliance && <span className="field-label">Modules preselected</span>}
            {!img.appliance && <div className="chips">
              {modules.map((m) => {
                const on = d.modules.includes(m.id)
                return <button key={m.id} type="button" className={on ? 'chip tag' : 'chip'} aria-pressed={on}
                  onClick={() => setD({ modules: on ? d.modules.filter((x) => x !== m.id) : [...d.modules, m.id] })}>{on && <Icon name="check" size={12} />}{m.name}</button>
              })}
            </div>}
          </>
        )}
        {tab === 'preview' && (
          <>
            <p className="muted small">The cloud-init data of the build. Nothing is saved.</p>
            <ErrorBox error={previewError} />
            {preview === null && !previewError ? <p className="muted">Rendering…</p> : preview && <CodeBlock code={preview} />}
          </>
        )}
      </div>
      <div className="row gap" style={{ marginTop: 12, justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={!img.id || !img.url || !!idError} onClick={save}>Save & commit</button>
      </div>
    </Modal>
  )
}
