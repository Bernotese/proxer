import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api'
import { Badge, Card, CodeBlock, Empty, ErrorBox, Led, Modal, ReadOnlyNote } from '../components/ui'
import { DiffView, HubStateBadge, HubUpdateBadge } from '../components/HubBits'
import { cmpVersion, moduleUse, plural, sourceLabel, onHubQuery, takeHubQuery, useHub, useHubSources, when } from '../hub'
import { Icon, categoryLook } from '../components/icons'
import { useRole } from '../me'
import AddToMachine from '../components/AddToMachine'
import { ConnectInstead, useConnectable } from '../components/ConnectInstead'
import type { IntegrationType, HubCatalog, HubFile, HubModule, HubPreview, HubSet, HubSource, MachineRef, Module, StepInfo, UsageRef } from '../types'
import { usageHref, usageLabel } from '../usage'
import { CatalogFilter } from '../components/CatalogFilter'
import { ModIcon } from '../components/looks'
import { EffectList, StepTimeline } from '../components/ModuleWork'

/** Which sources the catalog comes from, and whether they could be reached. */
export function HubSources({ hub }: { hub: HubCatalog }) {
  if (!hub.sources.length) return <p className="status-line warn-text"><Led tone="warn" />No hub is set. Add the address of an index under <a href="#/settings/hub">Settings &gt; Hub</a>.</p>
  return (
    <div className="hub-sources">
      {hub.sources.map((s) => (
        <p key={s.url} className="status-line">
          <Led tone={s.ok ? 'ok' : 'warn'} />
          <span>
            <strong>{s.name || s.url}</strong>{' '}
            {s.ok ? <span className="muted">read {when(s.fetched_at)}</span>
              : <span className="warn-text">could not be reached{s.error ? `: ${s.error}` : ''}.{' '}
                {s.bundled ? 'The snapshot inside Proxer stands in, so newer versions are not shown.' : s.fetched_at ? `Showing what was read ${when(s.fetched_at)}.` : ''}</span>}
            {s.ok && s.bundled && <span className="muted"> · from the snapshot inside Proxer</span>}
          </span>
        </p>
      ))}
    </div>
  )
}

// --- the hub view of the Modules page ---------------------------------------------------------
type HubFilter = 'all' | 'available' | 'installed' | 'updates'
const HUB_FILTERS: [HubFilter, string, (m: HubModule) => boolean][] = [
  ['all', 'All', () => true],
  ['available', 'Not installed', (m) => !m.installed],
  ['installed', 'In the workspace', (m) => !!m.installed],
  ['updates', 'Update available', (m) => !!m.update],
]

/** What every machine should have: the first setup and the baseline offer it, it is no entry of the catalog. */
export const BASE_SETUP = 'base'

/** The hub's modules: search, categories, a preview before anything is installed. Its applications are under Apps. */
export function HubView({ onChanged }: { onChanged: () => void }) {
  const { canWrite } = useRole()
  const { hub, error, load, refresh, refreshing } = useHub()
  const connectable = useConnectable()
  const [query, setQuery] = useState(takeHubQuery)
  useEffect(() => onHubQuery(() => setQuery(takeHubQuery())), [])
  const [category, setCategory] = useState('')
  const [filter, setFilter] = useState<HubFilter>('all')
  const [open, setOpen] = useState<HubModule | null>(null)
  const [openSet, setOpenSet] = useState<HubSet | null>(null)
  const [upload, setUpload] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  // a module that was just installed: the next thing is a machine to put it on
  const [added, setAdded] = useState<Installed | null>(null)
  const [adding, setAdding] = useState(false)
  // the install was started somewhere down the list: what it says, and the way on, come into view
  const noteLine = useRef<HTMLParagraphElement>(null)
  useEffect(() => { if (added) noteLine.current?.scrollIntoView?.({ block: 'center' }) }, [added])
  const done = (msg: string, installed?: Installed) => { setOpen(null); setOpenSet(null); setUpload(false); setNote(msg); setAdded(installed ?? null); load(); onChanged() }

  if (!hub) return <><ErrorBox error={error} />{!error && <p className="muted">Reading the hub…</p>}</>
  // what Proxer adds by itself is no choice: shown only when it has an update
  const list = hub.modules.filter((m) => !m.helper_for?.length || !!m.update)
  const categories = [...new Set(list.map((m) => m.category))].sort()
  const test = HUB_FILTERS.find(([f]) => f === filter)![2]
  const q = query.trim().toLowerCase()
  const shown = list.filter((m) => test(m) && (!category || m.category === category)
    && (!q || `${m.name} ${m.id} ${m.description} ${m.category}`.toLowerCase().includes(q)))
  const groups = [...new Set(shown.map((m) => m.category))].sort()
  // a state or a category is about single modules: what belongs together steps aside
  const whole = filter === 'all' && !category
  const sets = hub.sets.filter((s) => s.id !== BASE_SETUP && (!q || `${s.name} ${s.id} ${s.description} ${[...s.modules, ...s.images].join(' ')}`.toLowerCase().includes(q)))
  const apps = q ? (hub.app_sets ?? []).filter((a) => `${a.name} ${a.id} ${a.description}`.toLowerCase().includes(q)) : []

  return (
    <>
      <ErrorBox error={error} />
      <div className="row gap center wrap hub-bar">
        <div className="grow"><HubSources hub={hub} /></div>
        <button onClick={refresh} disabled={refreshing} title="Read every hub index again now"><Icon name="loop" size={14} /> {refreshing ? 'Reading…' : 'Refresh'}</button>
        {canWrite && <button onClick={() => setUpload(true)} title="Add a module or an app from an archive (.tar.gz) on this computer"><Icon name="up" size={14} /> Upload archive</button>}
      </div>
      {note && <p ref={noteLine} className="status-line ok-text" role="status"><Led tone="ok" /><span>{note}</span>
        {added && canWrite && <button className="primary small" onClick={() => setAdding(true)}>Add to a machine…</button>}
        {added && <a className="small" href={`#/modules/${encodeURIComponent(added.id)}`}>Open the module</a>}</p>}
      {adding && added && <AddToMachine module={added} onClose={() => setAdding(false)} />}

      <CatalogFilter query={query} onQuery={setQuery} label="Search the hub" placeholder="Search the hub: name, description…"
        show={filter} onShow={(f) => setFilter(f as HubFilter)} options={HUB_FILTERS.map(([f, label, fn]) => [f, label, list.filter(fn).length])}
        category={category} onCategory={setCategory} categories={categories} />
      {apps.length > 0 && <p className="status-line"><Icon name="grid" size={14} /><span>{apps.map((a) => a.name).join(', ')} {apps.length === 1 ? 'is an app' : 'are apps'}: set {apps.length === 1 ? 'it' : 'them'} up under <a href="#/apps/new">Apps</a>.</span></p>}
      {whole && sets.length > 0 && (
        <section className="mod-group">
          <h3 className="mod-group-head"><Icon name="layers" size={14} /> Several modules at once <span className="muted">{sets.length}</span></h3>
          <div className="mod-grid compact">
            {sets.map((s) => {
              const total = s.modules.length + s.images.length
              return (
                <div key={s.id} className="mod-card compact hub-set">
                  <div className="mod-card-head">
                    <span className="mod-icon c-blue" style={{ width: 32, height: 32 }}><Icon name="layers" size={16} /></span>
                    <div className="grow">
                      <div className="row gap center"><strong className="ellipsis">{s.name}</strong><span className="muted small mono ellipsis">{s.id}</span></div>
                      <div className="mod-line" title={s.description}>{s.description}</div>
                    </div>
                  </div>
                  <div className="chips small">
                    {[...s.modules, ...s.images].map((id) => <span key={id} className={s.missing.includes(id) ? 'chip' : 'chip tag'}>{!s.missing.includes(id) && <Icon name="check" size={12} />}{id}</span>)}
                  </div>
                  <div className="mod-meta">
                    <span>{total - s.missing.length} of {total} in the workspace</span>
                    <span className="grow" />
                    {s.missing.length === 0 ? <><Badge tone="ok">installed</Badge> <button className="small" onClick={() => setOpenSet(s)}>Show</button></>
                      : <button className="small" onClick={() => setOpenSet(s)}>{canWrite ? `Install ${plural(s.missing.length, 'part')}…` : 'Show'}</button>}
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      )}

      {!list.length && <Card><Empty title="The hub is empty">No hub index has modules. Check the indexes under <a href="#/settings/hub">Settings &gt; Hub</a>, or upload an archive.</Empty></Card>}
      {list.length > 0 && !shown.length && <p className="muted">No module in the hub matches. <button className="link" onClick={() => { setQuery(''); setFilter('all'); setCategory('') }}>Reset the filters</button></p>}
      {groups.map((g) => {
        const [icon, color] = categoryLook(g)
        const inGroup = shown.filter((m) => m.category === g).sort((x, y) => x.name.localeCompare(y.name))
        return (
          <section key={g} className="mod-group">
            <h3 className="mod-group-head"><span className={`dot c-${color}`} /><Icon name={icon} size={14} /> {g} <span className="muted">{inGroup.length}</span></h3>
            <div className="mod-grid compact">{inGroup.map((m) => <HubCard key={m.id} m={m} connect={connectable('module', m.id)} onOpen={() => setOpen(m)} />)}</div>
          </section>
        )
      })}

      {open && <HubModuleDialog id={open.id} versions={open.versions} sources={hub.sources} onClose={() => setOpen(null)} onDone={done} />}
      {openSet && <SetDialog set={openSet} hub={hub} onClose={() => setOpenSet(null)} onDone={done} />}
      {upload && <UploadDialog onClose={() => setUpload(false)} onDone={done} />}
    </>
  )
}

function HubCard({ m, connect, onOpen }: { m: HubModule; connect?: IntegrationType; onOpen: () => void }) {
  const action = !m.compatible ? null : m.update ? `Update to ${m.update}` : m.installed ? 'Show' : 'Preview & install'
  return (
    <div className="mod-card compact hub-card">
      <div className="mod-card-head">
        <ModIcon m={m} size={16} />
        <div className="grow">
          <div className="row gap center"><strong className="ellipsis">{m.name}</strong><span className="muted small mono ellipsis">{m.id}</span></div>
          <div className="mod-line" title={m.description}>{m.description || <span className="muted">No description.</span>}</div>
        </div>
        <span className="muted small mono" title={`Versions in the hub: ${m.versions.join(', ')}`}>{m.latest}</span>
      </div>
      <div className="mod-meta">
        {m.installed ? <><HubStateBadge state={m.installed.state} /><span title="Version in the workspace">{m.installed.version}</span></> : <Badge>not installed</Badge>}
        {m.update && <HubUpdateBadge version={m.update} />}
        {!m.compatible && <Badge tone="warn" title={`Needs Proxer ${m.min_proxer} or newer`}>needs Proxer {m.min_proxer}</Badge>}
        {m.requires.map((r) => <span key={r} className="chip">needs {r}</span>)}
        {m.conflicts.map((r) => <span key={r} className="chip conflict">not with {r}</span>)}
        <span className="grow" />
        {m.os.length > 0 && <span title="Systems">{m.os.join(', ')}</span>}
        <ConnectInstead type={connect} />
        {action && <button className="small" onClick={onOpen}>{action}</button>}
      </div>
    </div>
  )
}

// --- preview of one version: install or update -------------------------------------------------
type PreviewTab = 'does' | 'steps' | 'commands' | 'files'
const FILE_TONE: Record<HubFile['status'], 'ok' | 'drift' | 'bad' | 'neutral'> = { added: 'ok', changed: 'drift', removed: 'bad', same: 'neutral' }

/**
 * What a version of a hub module would do, before it is installed: what it changes, its steps, every shell line it runs on a
 * guest and its files (as a diff against the module in the workspace). The one button installs or updates.
 */
/** A module that an install just brought into the workspace. */
type Installed = { id: string; name: string }

export function HubModuleDialog({ id, version, versions = [], sources: given, onClose, onDone }: {
  id: string; version?: string; versions?: string[]; sources?: HubSource[]; onClose: () => void
  /** `installed`: the module is new in the workspace and can go on a machine (a helper of a database server cannot). */
  onDone: (message: string, installed?: Installed) => void
}) {
  const { canWrite, role } = useRole()
  const loaded = useHubSources(!!given)
  const connectable = useConnectable()
  const sources = given ?? loaded
  const [ver, setVer] = useState(version ?? '')
  // the answer is kept with the version it was asked for, so a slower answer for another version is never shown
  const [got, setGot] = useState<{ ver: string; p?: HubPreview; error?: string } | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [tab, setTab] = useState<PreviewTab | null>(null)
  const [mode, setMode] = useState<'replace' | 'keep' | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let stale = false
    api.hubModule(id, ver || undefined).then((r) => { if (!stale) setGot({ ver, p: r }) }).catch((e) => { if (!stale) setGot({ ver, error: (e as Error).message }) })
    return () => { stale = true }
  }, [id, ver])
  const p = got?.ver === ver ? got.p ?? null : null
  const error = actionError ?? (got?.ver === ver ? got.error ?? null : null)
  const setError = setActionError

  const inst = p?.installed ?? null
  const kind = !p ? null : !inst ? 'install' : inst.state === 'own' ? 'own' : inst.version === p.version ? 'same' : 'update'
  const older = !!p && !!inst && cmpVersion(p.version, inst.version) < 0
  const changed = (p?.files ?? []).filter((f) => f.status !== 'same')
  const shownTab: PreviewTab = tab ?? (kind === 'update' ? 'files' : p?.module.effects ? 'does' : 'steps')  // an answer without a summary: the steps speak
  const steps: StepInfo[] = p?.module.step_info ?? []
  const handlers = Object.entries(p?.module.handlers ?? {})
  const inputs = Object.keys(p?.module.inputs ?? {})
  const needsMode = kind === 'update' && inst?.state === 'modified'
  // the installed version of a module changed here: the hub's files can be put back
  const canReset = kind === 'same' && inst?.state === 'modified'

  const run = async () => {
    if (!p) return
    setBusy(true); setError(null)
    try {
      if (kind === 'install') {
        const r = await api.hubInstall(id, p.version)
        const also = r.installed.filter((x) => x.id !== id).map((x) => x.id)
        onDone(`Installed ${p.module.name} ${p.version}${also.length ? `, and what it needs: ${also.join(', ')}` : ''}.`,
          p.module.helper_for?.length ? undefined : { id, name: p.module.name })
      } else if (canReset) {
        const r = await api.hubUpdate(id, { version: p.version, mode: 'replace' })
        onDone(`${p.module.name} is back as the hub delivered ${r.version}.`)
      } else {
        const r = await api.hubUpdate(id, { version: p.version, ...(needsMode && mode ? { mode } : {}) })
        const brought = r.installed?.length ? ` Also installed, because it needs them: ${r.installed.map((x) => x.id).join(', ')}.` : ''
        onDone((mode === 'keep' ? `Kept your ${p.module.name}; it now counts as version ${r.version}.` : `${p.module.name} is now version ${r.version}.`) + brought)
      }
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const label = kind === 'install' ? `Install ${p?.version ?? ''}` : older ? `Go back to ${p?.version ?? ''}` : `Update to ${p?.version ?? ''}`

  return (
    <Modal title={p ? `${p.module.name} ${p.version}` : `Module ${id}`} onClose={onClose} className="wide">
      <ErrorBox error={error} />
      {!p && !error && <p className="muted">Fetching the module from the hub…</p>}
      {p && <>
        <div className="row gap center wrap hub-preview-head">
          <ModIcon m={p.module} size={18} />
          <div className="grow">
            <div>{p.module.description}</div>
            <div className="muted small">From {sourceLabel(p.source, sources)}{p.module.os?.length ? ` · for ${p.module.os.join(', ')}` : ''}
              {inputs.length > 0 && <> · {plural(inputs.length, 'input')}: {inputs.join(', ')}</>}</div>
          </div>
          {inst && <span className="row gap center"><HubStateBadge state={inst.state} /><span className="muted small">{inst.version} in the workspace</span></span>}
          {versions.length > 1 && (
            <label className="row gap center small">Version
              <select className="narrow-select" value={ver || p.version} onChange={(e) => { setVer(e.target.value); setMode(null); setActionError(null) }}>
                {versions.map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </label>
          )}
        </div>

        <div className="tabs" role="tablist">
          <button role="tab" aria-selected={shownTab === 'does'} className={shownTab === 'does' ? 'tab active' : 'tab'} onClick={() => setTab('does')}>What it does</button>
          <button role="tab" aria-selected={shownTab === 'steps'} className={shownTab === 'steps' ? 'tab active' : 'tab'} onClick={() => setTab('steps')}>Steps <span className="tab-count">{steps.length}</span></button>
          <button role="tab" aria-selected={shownTab === 'commands'} className={shownTab === 'commands' ? 'tab active' : 'tab'} onClick={() => setTab('commands')}>Commands on guests <span className="tab-count">{p.commands.length}</span></button>
          <button role="tab" aria-selected={shownTab === 'files'} className={shownTab === 'files' ? 'tab active' : 'tab'} onClick={() => setTab('files')}>{inst ? 'Changes' : 'Files'} <span className="tab-count">{inst ? changed.length : p.files.length}</span></button>
        </div>
        <div className="hub-preview-body">
          {shownTab === 'does' && <>
            <p className="muted small">What the module changes on a machine that uses it, read from its steps. Installing it here changes no machine yet.</p>
            {p.module.effects ? <EffectList effects={p.module.effects} ports={p.module.ports} /> : <p className="muted small">There is no summary of this version. See its steps and commands.</p>}
          </>}
          {shownTab === 'steps' && <>
            <p className="muted small">In this order. Each step checks first and changes only what differs; click one for its check, its parameters and its code.</p>
            <StepTimeline steps={steps} inputs={p.module.inputs} />
            {handlers.length > 0 && <>
              <h3 className="muted">At the end <span className="small">(once, and only if a step that names it changed something)</span></h3>
              <StepTimeline steps={handlers.map(([k, s]) => ({ ...s, label: k }))} inputs={p.module.inputs} handler />
            </>}
          </>}
          {shownTab === 'commands' && (p.commands.length === 0
            ? <p className="muted">This module runs no shell commands of its own. It works with packages, files and services only.</p>
            : <>
              <p className="muted small">Every shell line of the module's command steps, as written. They run as root on the machines that use the module; <code>{'{{ … }}'}</code> is filled in per machine.</p>
              <CodeBlock code={p.commands.join('\n')} />
            </>)}
          {shownTab === 'files' && <FileList files={p.files} installed={!!inst} />}
        </div>

        {p.requires_missing.length > 0 && kind === 'install' && (
          <p className="status-line"><Led tone="busy" />Needs {p.requires_missing.join(', ')}, not in the workspace yet: installed along with it, in its newest version.</p>
        )}
        {kind === 'own' && <p className="status-line warn-text"><Led tone="warn" />A module of your own with the id <code>{id}</code> is in the workspace. The hub's module cannot be installed beside it; remove or rename yours first.</p>}
        {kind === 'same' && <p className="status-line"><Led tone="ok" />This version is in the workspace{inst?.state === 'modified' ? ', with your changes (see Changes)' : ''}.</p>}
        {needsMode && (
          <fieldset className="hub-choice">
            <legend>You changed this module. What should happen to your version?</legend>
            <label className="check"><input type="radio" name="hub-mode" checked={mode === 'replace'} onChange={() => setMode('replace')} />
              <span><strong>Take the new version</strong> <span className="muted small">The files become the hub's {p.version}. Your changes are dropped (they stay in the git history).</span></span></label>
            <label className="check"><input type="radio" name="hub-mode" checked={mode === 'keep'} onChange={() => setMode('keep')} />
              <span><strong>Keep mine</strong> <span className="muted small">No file changes. The module only counts as {p.version} from now on, so this hint goes away; it stays "modified".</span></span></label>
          </fieldset>
        )}
        <div className="row gap modal-foot center">
          {!canWrite && <ReadOnlyNote role={role} />}
          <ConnectInstead type={connectable('module', id)} />
          <span className="grow" />
          <button onClick={onClose}>{kind === 'same' || kind === 'own' ? 'Close' : 'Cancel'}</button>
          {canWrite && (kind === 'install' || kind === 'update') && (
            <button className="primary" disabled={busy || (needsMode && !mode)} onClick={run}>{busy ? 'Working…' : needsMode && mode === 'keep' ? `Keep mine, mark as ${p.version}` : label}</button>
          )}
          {canWrite && canReset && changed.length > 0 && (
            <button className="danger" disabled={busy} onClick={run} title="The files become the hub's again. Your changes stay in the git history.">{busy ? 'Working…' : `Drop my changes, back to the hub's ${p.version}`}</button>
          )}
        </div>
      </>}
    </Modal>
  )
}

function FileList({ files, installed }: { files: HubFile[]; installed: boolean }) {
  const same = files.filter((f) => f.status === 'same')
  const rest = files.filter((f) => f.status !== 'same')
  return (
    <div className="stack tight">
      <p className="muted small">{installed
        ? 'From the module in the workspace to this version. Green lines are added, red lines go away.'
        : 'The files this version writes to modules/ in the workspace.'}</p>
      {installed && rest.length === 0 && <p className="muted">No file differs from the module in the workspace.</p>}
      {rest.map((f, i) => (
        <details key={f.path} className="hub-file" open={installed || i === 0}>
          <summary><code>{f.path}</code> <Badge tone={FILE_TONE[f.status]}>{f.status}</Badge></summary>
          {f.diff ? <DiffView diff={f.diff} /> : <p className="muted small">No text to show (a binary or empty file).</p>}
        </details>
      ))}
      {same.length > 0 && <p className="muted small">{plural(same.length, 'file')} unchanged: {same.map((f) => f.path).join(', ')}</p>}
    </div>
  )
}

// --- several modules at once ----------------------------------------------------------------------------------------
/** `inBaseline`: for the base setup, whose modules always go into the baseline: those that are in it. */
export function SetDialog({ set, hub, inBaseline, onClose, onDone }: { set: HubSet; hub: HubCatalog; inBaseline?: string[]; onClose: () => void; onDone: (message: string) => void }) {
  const { canWrite, role } = useRole()
  const [withImages, setWithImages] = useState(!inBaseline && set.images.length > 0)
  const [baseline, setBaseline] = useState(!!inBaseline)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const mods = new Map(hub.modules.map((m) => [m.id, m]))
  const missingMods = set.modules.filter((id) => set.missing.includes(id))
  const missingImages = set.images.filter((id) => set.missing.includes(id))
  const n = missingMods.length + (withImages ? missingImages.length : 0)
  const run = async () => {
    setBusy(true); setError(null)
    try {
      const r = await api.hubInstallSet(set.id, { images: withImages, baseline })
      const parts = [r.installed.length ? `${plural(r.installed.length, 'module')} (${r.installed.map((x) => x.id).join(', ')})` : '',
        r.images?.length ? `${plural(r.images.length, 'image')} (${r.images.join(', ')})` : ''].filter(Boolean)
      // the answer names the modules the baseline did not have yet
      const inBaseline = !baseline ? '' : r.baseline?.length ? ` Put into the baseline: ${r.baseline.join(', ')}.` : ' The baseline had its modules already.'
      onDone((parts.length ? `${set.name}: installed ${parts.join(' and ')}.` : `${set.name}: everything was in the workspace already.`) + inBaseline)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Modal title={set.name} onClose={onClose}>
      <ErrorBox error={error} />
      <p>{set.description}</p>
      <p className="muted small">{inBaseline ? 'Every machine that takes the baseline gets these modules with the next rollout. ' : ''}What is missing comes from the hub in its newest version. What is there stays as it is.</p>
      <ul className="hub-set-list">
        {set.modules.map((id) => {
          const m = mods.get(id)
          const there = !set.missing.includes(id)
          return (
            <li key={id}>
              <Led tone={there ? 'ok' : 'none'} />
              <span className="grow"><strong>{m?.name ?? id}</strong> <span className="muted small mono">{id}</span>
                {m?.description && <div className="muted small">{m.description}</div>}</span>
              <span className="muted small">{inBaseline?.includes(id) ? 'in the baseline' : there ? `in the workspace${m?.installed ? ` (${m.installed.version})` : ''}` : m ? `installs ${m.latest}` : 'not in the hub'}</span>
            </li>
          )
        })}
        {!inBaseline && set.images.map((id) => {
          const there = !set.missing.includes(id)
          return (
            <li key={`img-${id}`}>
              <Led tone={there ? 'ok' : 'none'} />
              <span className="grow"><strong>{hub.images.find((i) => i.id === id)?.name ?? id}</strong> <span className="muted small">image</span></span>
              <span className="muted small">{there ? 'in the workspace' : withImages ? 'is added' : 'left out'}</span>
            </li>
          )
        })}
      </ul>
      {!inBaseline && missingImages.length > 0 && canWrite && (
        <label className="check"><input type="checkbox" checked={withImages} onChange={(e) => setWithImages(e.target.checked)} /> Also add {plural(missingImages.length, 'image')}</label>
      )}
      {canWrite && !inBaseline && (
        <label className="check"><input type="checkbox" checked={baseline} onChange={(e) => setBaseline(e.target.checked)} />
          <span>Put these modules into the baseline <span className="muted small">Every machine that takes the baseline then gets them with the next rollout.</span></span></label>
      )}
      <div className="row gap modal-foot center">
        {!canWrite && <ReadOnlyNote role={role} />}
        <span className="grow" />
        <button onClick={onClose}>Cancel</button>
        {canWrite && <button className="primary" disabled={busy || (n === 0 && !baseline)} onClick={run}>{busy ? 'Installing…' : n === 0 ? (baseline ? 'Put into the baseline' : 'Nothing to install') : inBaseline ? 'Install and put into the baseline' : `Install ${plural(n, 'part')}`}</button>}
      </div>
    </Modal>
  )
}

/** The base setup for the baseline: a button while something of it is missing there, with a look before it changes anything. */
export function BaseSetup({ inBaseline, onDone }: { inBaseline: string[]; onDone: (message: string) => void }) {
  const [hub, setHub] = useState<HubCatalog | null>(null)
  const [open, setOpen] = useState(false)
  useEffect(() => { api.hub().then(setHub).catch(() => { /* no hub, no offer */ }) }, [])
  const base = hub?.sets.find((s) => s.id === BASE_SETUP)
  if (!hub || !base || base.modules.every((id) => inBaseline.includes(id))) return null
  return (
    <>
      <button className="small" onClick={() => setOpen(true)}><Icon name="plus" size={14} /> Add the base setup</button>
      {open && <SetDialog set={base} hub={hub} inBaseline={inBaseline} onClose={() => setOpen(false)} onDone={(m) => { setOpen(false); api.hub().then(setHub).catch(() => {}); onDone(m) }} />}
    </>
  )
}

// --- upload of a module archive ----------------------------------------------------------------------
export function UploadDialog({ onClose, onDone }: { onClose: () => void; onDone: (message: string) => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [replace, setReplace] = useState(false)
  const [exists, setExists] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async () => {
    if (!file) return
    setBusy(true); setError(null)
    try {
      const r = await api.hubUpload(file, replace)
      onDone(`Installed from the archive: ${r.installed.map((x) => `${x.id} ${x.version}`).join(', ')}.`)
    } catch (e) {
      // 409 = it is in the workspace: offer to replace it
      if (e instanceof ApiError && e.status === 409) setExists(true)
      setError((e as Error).message)
    } finally { setBusy(false) }
  }
  return (
    <Modal title="Upload an archive" onClose={onClose} className="narrow">
      <ErrorBox error={error} />
      <p className="muted small">A <code>.tar.gz</code> with a module (<code>module.yaml</code>) or an app (<code>set.yaml</code>) in one folder named like it: the form the hub publishes. Proxer checks everything before it writes anything.</p>
      <label className="field">
        <span className="field-label">Archive</span>
        <input type="file" accept=".tar.gz,.tgz,application/gzip" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setError(null); setExists(false); setReplace(false) }} />
        <span className="field-hint">{file ? `${file.name}, ${Math.max(1, Math.round(file.size / 1024))} KiB` : 'At most 5 MiB unpacked, 1 MiB per file.'}</span>
      </label>
      {exists && <label className="check"><input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} /> Replace the one in the workspace with the one from the archive</label>}
      <div className="row gap modal-foot">
        <span className="grow" />
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={!file || busy || (exists && !replace)} onClick={run}>{busy ? 'Uploading…' : exists ? 'Replace & commit' : 'Upload & install'}</button>
      </div>
    </Modal>
  )
}

// --- remove a module ----------------------------------------------------------------------------------
/** Removing a module: shows where it is still used; the API refuses while something names it. */
export function RemoveModuleDialog({ m, onClose, onRemoved }: { m: Module; onClose: () => void; onRemoved: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const [usedBy, setUsedBy] = useState<string[] | null>(null)
  const [busy, setBusy] = useState(false)
  const state = m.hub?.state ?? 'own'
  const [machines, setMachines] = useState<MachineRef[]>([])
  useEffect(() => { api.machines().then(setMachines).catch(() => { /* the names are shown without knowing VM or host */ }) }, [])
  // before the API is asked, the module itself says which machines list it; the API's answer then names everything
  // jobs, images and modules that name it: the list of a hub module's API answer has them too, this one is there first
  const [refs, setRefs] = useState<UsageRef[]>([])
  useEffect(() => { api.usage('module', m.id).then((u) => setRefs(u.used_by.filter((r) => !['vm', 'host', 'baseline'].includes(r.kind)))).catch(() => { /* the removal does not depend on it */ }) }, [m.id])
  const needing = refs.filter((r) => r.kind === 'module')
  const kindOf = (n: string) => machines.find((x) => x.name === n)?.kind ?? 'vm'
  const known = [...(m.in_baseline ? ['baseline'] : []), ...m.used_by.map((n) => `${kindOf(n)}:${n}`)]
  const blocked = (usedBy ?? (known.length ? known : null))?.map(moduleUse) ?? null
  const run = async () => {
    setBusy(true); setError(null)
    try {
      // a hub module goes through the hub, which refuses while anything names it; DELETE /api/modules is for your own
      if (state === 'own') await api.deleteModule(m.id)
      else await api.hubRemove(m.id)
      onRemoved()
    } catch (e) {
      // the list below says it readably; the message would only repeat it with the raw names
      if (e instanceof ApiError && e.usedBy?.length) setUsedBy(e.usedBy)
      else setError((e as Error).message)
    } finally { setBusy(false) }
  }
  return (
    <Modal title={`Remove ${m.name}`} onClose={onClose} className="narrow">
      <ErrorBox error={error} />
      {blocked ? <>
        <p><strong>{m.name}</strong> cannot be removed yet, because it is still used here:</p>
        <ul className="hub-used">
          {blocked.map((u) => (
            <li key={`${u.kind}:${u.name}`}><Icon name={u.icon} size={14} />
              {u.kind && <span className="hub-used-kind">{u.kind}</span>}
              {u.href ? <a className="accent" href={u.href}>{u.name}</a> : <span>{u.name}</span>}</li>
          ))}
        </ul>
        <p className="muted small">Take the module off these first: a machine under Machines → Modules, the baseline under Modules, a job in its steps, an image under New machines.</p>
      </> : <>
        <p>Remove <strong>{m.name}</strong> (<code>{m.id}</code>) from the workspace? {refs.length ? 'No machine uses it, but it is still named here:' : 'Nothing uses it.'}</p>
        {refs.length > 0 && <ul className="hub-used">{refs.map((r) => <li key={`${r.kind}:${r.id}`}><a className="accent" href={usageHref(r)}>{usageLabel(r)}</a>{r.how.length > 0 && <span className="muted">{r.how.join(', ')}</span>}</li>)}</ul>}
        {needing.length > 0 && <div className="warn small">{needing.length === 1 ? 'A module needs' : `${needing.length} modules need`} {m.name}: a machine with {needing.map((r) => r.id).join(' or ')} lacks what it builds on until {m.name} is back.</div>}
        <p className="muted small">{state === 'hub' ? 'It stays in the hub and can be installed again.'
          : state === 'modified' ? 'Your changes to it go away with it (they stay in the git history). The hub\'s version can be installed again.'
            : 'It is a module of your own: it exists only in this workspace and its git history.'} Machines are not touched: what the module set up on them stays.</p>
      </>}
      <div className="row gap modal-foot">
        <span className="grow" />
        <button onClick={onClose}>{blocked ? 'Close' : 'Cancel'}</button>
        {!blocked && <button className="danger" disabled={busy} onClick={run}><Icon name="trash" size={14} /> {busy ? 'Removing…' : 'Remove & commit'}</button>}
      </div>
    </Modal>
  )
}
