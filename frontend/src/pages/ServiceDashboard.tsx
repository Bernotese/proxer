import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent } from 'react'
import { onWrite, seen } from '../answers'
import { api, ApiError } from '../api'
import { categoryLook, Icon, ICON_NAMES } from '../components/icons'
import { connectionLook, IconTile, ModIcon, type Look } from '../components/looks'
import { ask } from '../components/Confirm'
import DocsLink from '../components/DocsLink'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { Badge, Empty, ErrorBox, Field, Led, Modal, PageSkeleton } from '../components/ui'
import { appHref } from '../apps'
import { stateText } from '../labmap'
import { copyText } from '../copy'
import { useRole } from '../me'
import { reloadApp, useDirtyGuard } from '../router'
import { configOf, draftOf, KIOSK, linkId, place, put, renameGroup, reportOf, sections, sharedUrl, shortUrl, step, stepGroup, summary, urlProblem, type Draft } from '../serviceDashboard'
import { useTheme } from '../theme'
import { DASHBOARD_COLORS, type DashboardLink, type DashboardReport, type DashboardTile } from '../types'

const URL = '/api/dashboard'
const POLL_MS = 15_000

/** The dashboard, asked again while somebody looks. A failed question leaves the last answer, and says so. */
function useDashboard() {
  const [data, setData] = useState(() => seen<DashboardReport>(URL))
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => api.dashboard().then((r) => { setData(r); setError(null) }, (e) => setError((e as Error).message)), [])
  useEffect(() => {
    void load()
    const look = () => { if (!document.hidden) void load() }
    const timer = window.setInterval(look, POLL_MS)
    document.addEventListener('visibilitychange', look)
    const off = onWrite(look)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', look); off() }
  }, [load])
  return { data, error, setData }
}

const LOOK: Record<DashboardTile['kind'], Look> = { app: ['grid', 'gray'], service: ['plug', 'gray'], host: ['globe', 'purple'], proxmox: ['server', 'coral'], link: ['link', 'blue'] }
function Mark({ t, size }: { t: DashboardTile; size: number }) {
  if (t.kind === 'app' && !t.icon && !t.color) return <ModIcon m={{ id: t.set, category: t.category ?? '', icon: t.set_icon ?? '' }} size={size} />
  const [icon, hue] = t.kind === 'app' ? categoryLook(t.category ?? '', t.set_icon) : t.kind === 'service' ? connectionLook(t.capabilities ?? []) : LOOK[t.kind]
  return <IconTile look={[t.icon || icon, t.color || hue]} size={size} />
}

function Face({ t, checked }: { t: DashboardTile; checked: number }) {
  return (
    <>
      <Mark t={t} size={24} />
      <span className="sd-text">
        <strong>{t.name}</strong>
        <span className="sd-sub">{t.description || (t.url ? shortUrl(t.url) : 'no web address')}</span>
        {t.state && <span className={`mrow-state ${t.state.state}`} title={t.state.detail}><Led tone={t.state.state} /><span>{stateText(t.state, checked)}</span></span>}
        {!t.state && t.kind === 'host' && <span className="mrow-state none" title="Proxer does not ask whether it answers. Add its address under External services to watch it."><Led tone="none" /><span>not watched</span></span>}
      </span>
    </>
  )
}

/** Drawn for the lasting link: whoever looks has no login, so nothing leads into Proxer. */
const Shared = createContext(false)

/** Where Proxer itself has the thing; for a tile without an address, and in the menu of the editor. */
const inProxer = (t: DashboardTile) => {
  const id = t.id.slice(t.id.indexOf(':') + 1)
  return t.kind === 'app' ? appHref(id) : t.kind === 'service' ? `#/integrations/${encodeURIComponent(id)}` : null
}

/** A tile that is down has an edge in red: on a wall the lamp alone is too small. */
const face = (t: DashboardTile) => (t.state?.state === 'bad' ? 'sd-tile down' : 'sd-tile')
function Tile({ t, checked }: { t: DashboardTile; checked: number }) {
  const shared = useContext(Shared), own = shared ? null : inProxer(t)
  if (t.url) return <a className={face(t)} href={t.url} target="_blank" rel="noreferrer" title={t.url}><Face t={t} checked={checked} /></a>
  return own ? <a className={face(t)} href={own} target="_blank" rel="noreferrer"><Face t={t} checked={checked} /></a> : <div className={face(t)}><Face t={t} checked={checked} /></div>
}

/** Up to this many tiles are drawn larger on a wide kiosk. */
const FEW = 12
/** Groups with few tiles stand side by side: each is as many columns wide as it has tiles (`--n`, .sd-flow). */
function Board({ d, checked, q }: { d: Draft; checked: number; q: string }) {
  const shown = sections(d, q)
  if (!shown.length) return q ? <p className="muted" role="status">Nothing here is called “{q}”.</p> : null
  return (
    <div className="sd-fit"><div className={`sd-board sd-flow${shown.reduce((n, s) => n + s.tiles.length, 0) <= FEW ? ' few' : ''}`}>
      {shown.map((s) => (
        <section key={s.name} aria-label={s.name} style={{ '--n': s.tiles.length } as CSSProperties}>
          <h2 className="sd-group">{s.name}</h2>
          <div className="sd-grid">{s.tiles.map((t) => <Tile key={t.id} t={t} checked={checked} />)}</div>
        </section>
      ))}
    </div></div>
  )
}

/** The field that filters while one types; Enter opens the first tile. */
function Find({ q, setQ, d }: { q: string; setQ: (q: string) => void; d: Draft }) {
  const open = (e: FormEvent) => {
    e.preventDefault()
    const first = q && sections(d, q).flatMap((s) => s.tiles).find((t) => t.url)
    if (first) window.open(first.url, '_blank', 'noopener,noreferrer')
  }
  return <form role="search" onSubmit={open}><input className="search" type="search" placeholder="Find a service" aria-label="Find a service, Enter opens the first" value={q} onChange={(e) => setQ(e.target.value)} /></form>
}

function Facts({ tiles }: { tiles: DashboardTile[] }) {
  const { ok, watched, unwatched, look } = summary(tiles)
  if (!watched) return null
  return (
    <div className="page-facts" role="status">
      <span className="fact"><Led tone={look.length ? look.some((t) => t.state.state === 'bad') ? 'bad' : 'warn' : 'ok'} />{look.length ? `${look.slice(0, 2).map((t) => t.name).join(', ')}${look.length > 2 ? ` and ${look.length - 2} more` : ''} ${look.length === 1 ? 'needs' : 'need'} a look` : ok === watched ? unwatched ? watched === 1 ? 'The watched service answers' : `All ${watched} watched services answer` : 'All services answer' : `${ok} of ${watched} services answer`}</span>
    </div>
  )
}

export default function ServiceDashboard() {
  const { data, error, setData } = useDashboard()
  const { canWrite, admin } = useRole()
  const [q, setQ] = useState('')
  const [linking, setLinking] = useState(false)
  const [draft, setDraft] = useState<Draft | null>(null)
  const shown = useMemo(() => data && draftOf(data), [data])
  if (!data || !shown) return error ? <ErrorBox error={error} /> : <PageSkeleton title="Dashboard" />
  if (draft) return <Editor start={draft} data={data} onClose={(r) => { if (r) setData(r); setDraft(null) }} />
  const empty = !shown.tiles.some((t) => !t.hidden)
  return (
    <>
      <div className="page-head">
        <div>
          <div className="title-row"><h1>{data.title || 'Dashboard'}</h1><Facts tiles={data.tiles} /></div>
          <p>Your services, one click away. <DocsLink to="dashboard" /></p>
        </div>
        <div className="row gap wrap">
          {/* limited accounts get no config: they cannot save it either */}
          {canWrite && data.config && <button onClick={() => setDraft(shown)}><Icon name="edit" />Edit</button>}
          {admin && <button onClick={() => setLinking(true)}><Icon name="link" />Lasting link</button>}
          <a className="btn-link" href={KIOSK} target="_blank" rel="noreferrer"><Icon name="external" />Open in a new tab</a>
        </div>
      </div>
      <ErrorBox error={error ?? data.error} />
      {empty ? <Empty title="Nothing to open yet">Apps with a web address, external services and proxy hosts show up here by themselves.</Empty>
        : <><div className="toolbar"><Find q={q} setQ={setQ} d={shown} /></div><Board d={shown} checked={data.checked} q={q} /></>}
      {linking && <LinkDialog onClose={() => setLinking(false)} />}
    </>
  )
}

// --- the lasting link ---------------------------------------------------------------------------------------
function LinkDialog({ onClose }: { onClose: () => void }) {
  const [link, setLink] = useState<DashboardLink | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  useEffect(() => { api.dashboardLink().then(setLink, (e) => setError((e as Error).message)) }, [])
  const act = async (what: () => Promise<DashboardLink>) => {
    setBusy(true); setError(null); setCopied(false)
    try { setLink(await what()) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const make = async () => {
    if (link?.active && !await ask('Make a new link? The one there is stops working at once.', { action: 'Make a new link', danger: true })) return
    await act(api.makeDashboardLink)
  }
  const end = async () => {
    if (!await ask('Switch the link off? Every screen that shows it stops at once.', { action: 'Switch off', danger: true })) return
    await act(async () => { await api.endDashboardLink(); return { active: false, created: null, by: null } })
  }
  const url = link?.key && sharedUrl(link.key)
  return (
    <Modal className="narrow" title="Lasting link" onClose={onClose}>
      <div className="stack">
        <p>An address that always shows this dashboard, without a login and without an end. It opens nothing else of Proxer, but whoever has it sees the names, addresses and states of your services.</p>
        <ErrorBox error={error} />
        {url ? (
          <Field label="Address" hint="Save it now: it is shown only this once.">
            <input className="mono" readOnly value={url} onFocus={(e) => e.target.select()} />
          </Field>
        ) : link?.active && <p role="status">There is a link{link.created ? `, made on ${new Date(link.created * 1000).toLocaleDateString()}` : ''}{link.by ? ` by ${link.by}` : ''}. If you no longer have its address, make a new one.</p>}
        <div className="row gap wrap modal-foot">
          {link?.active && <button className="danger" disabled={busy} onClick={end}>Switch off</button>}
          <span className="grow" />
          <button onClick={onClose}>Close</button>
          {url ? <button className="primary" onClick={() => { copyText(url).then(() => setCopied(true), (e) => setError((e as Error).message)) }}><Icon name={copied ? 'check' : 'copy'} />{copied ? 'Copied' : 'Copy'}</button>
            : <button className={link?.active ? '' : 'primary'} disabled={busy || !link} onClick={make}>{link?.active ? 'Make a new link' : 'Make the link'}</button>}
        </div>
      </div>
    </Modal>
  )
}

// --- the editor ---------------------------------------------------------------------------------------------
function Editor({ start, data, onClose }: { start: Draft; data: DashboardReport; onClose: (saved?: DashboardReport) => void }) {
  const [d, setD] = useState(start)
  const [open, setOpen] = useState<DashboardTile | 'new' | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const drag = useRef<string | null>(null)
  const [over, setOver] = useState<string | null>(null)
  const dirty = d !== start
  const leave = useDirtyGuard(dirty)
  const shown = sections(d, '', true)
  const save = async () => {
    setSaving(true); setError(null)
    try { const r = await api.saveDashboard(configOf(d, data.config)); leave(); onClose(r) }
    catch (e) { setError((e as Error).message); setSaving(false) }
  }
  const drop = (group: string, before?: string) => {
    const id = drag.current
    drag.current = null; setOver(null)
    if (id) setD((now) => place(now, id, group, before))
  }
  const entries = (t: DashboardTile): MenuEntry[] => {
    const row = d.tiles.filter((x) => x.group === t.group), at = row.indexOf(t)
    return [
      { label: 'Edit…', icon: 'edit', onPick: () => setOpen(t) },
      ...(at > 0 ? [{ label: 'Move earlier', icon: 'up', onPick: () => setD(step(d, t.id, -1)) }] : []),
      ...(at < row.length - 1 ? [{ label: 'Move later', icon: 'down', onPick: () => setD(step(d, t.id, 1)) }] : []),
      t.kind === 'link' ? { label: 'Remove', icon: 'trash', onPick: () => setD({ ...d, tiles: d.tiles.filter((x) => x.id !== t.id) }) }
        : { label: t.hidden ? 'Show' : 'Hide', icon: 'eye', onPick: () => setD(put(d, { ...t, hidden: !t.hidden })) },
    ]
  }
  return (
    <>
      <div className="page-head">
        <div><h1>Edit the dashboard</h1><p>Drag tiles to where they belong, or use the menu of a tile.</p></div>
        <div className="row gap wrap"><button onClick={() => setOpen('new')}><Icon name="plus" />Add a link</button></div>
      </div>
      <div className="sd-title"><Field label="Title"><input value={d.title} maxLength={80} placeholder="Dashboard" onChange={(e) => setD({ ...d, title: e.target.value })} /></Field></div>
      <div className="sd-board">
        {shown.map((s, i) => (
          <section key={s.name} aria-label={s.name} onDragOver={(e) => { if (drag.current) e.preventDefault() }} onDrop={(e) => { e.preventDefault(); drop(s.name) }}>
            <div className="sd-group-edit">
              <GroupName name={s.name} onRename={(to) => setD((now) => renameGroup(now, s.name, to))} />
              <button className="icon-btn" disabled={i === 0} aria-label={`Move ${s.name} up`} title="Move the group up" onClick={() => setD(stepGroup(d, s.name, -1))}><Icon name="up" /></button>
              <button className="icon-btn" disabled={i === shown.length - 1} aria-label={`Move ${s.name} down`} title="Move the group down" onClick={() => setD(stepGroup(d, s.name, 1))}><Icon name="down" /></button>
            </div>
            <div className="sd-grid">
              {s.tiles.map((t) => (
                <div key={t.id} data-id={t.id} className={`sd-tile sd-edit${t.hidden ? ' sd-hidden' : ''}${over === t.id ? ' sd-over' : ''}`} draggable
                  onDragStart={(e) => { drag.current = t.id; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', t.name) }}
                  onDragEnd={() => { drag.current = null; setOver(null) }}
                  onDragOver={(e) => { if (drag.current && drag.current !== t.id) { e.preventDefault(); setOver(t.id) } }}
                  onDragLeave={() => setOver((o) => (o === t.id ? null : o))}
                  onDrop={(e) => { e.preventDefault(); e.stopPropagation(); drop(s.name, t.id) }}>
                  <Mark t={t} size={24} />
                  <span className="sd-text"><strong>{t.name}</strong><span className="sd-sub">{t.description || (t.url ? shortUrl(t.url) : 'no web address')}</span>{t.hidden && <span><Badge>hidden</Badge></span>}</span>
                  <RowMenu of={t.name} entries={entries(t)} />
                </div>
              ))}
            </div>
          </section>
        ))}
      </div>
      <ErrorBox error={error} />
      <div className="save-bar">
        <span className="grow muted small">{dirty ? 'Unsaved changes' : 'No changes'}</span>
        <button onClick={() => { leave(); onClose() }}>Cancel</button>
        <button className="primary" disabled={!dirty || saving} onClick={save}>{saving ? 'Saving…' : 'Save'}</button>
      </div>
      {open && <TileDialog tile={open === 'new' ? null : open} d={d} onClose={() => setOpen(null)} onDone={(t) => { setD(put(d, t)); setOpen(null) }} />}
    </>
  )
}

/** Takes the new name when the field is left, so that a half-typed one does not join two groups. */
function GroupName({ name, onRename }: { name: string; onRename: (to: string) => void }) {
  const [text, setText] = useState(name)
  const done = () => { if (text.trim()) onRename(text); else setText(name) }
  return <input value={text} maxLength={60} aria-label={`Name of the group ${name}`} onChange={(e) => setText(e.target.value)} onBlur={done} onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }} />
}

const NEW: DashboardTile = {
  id: '', kind: 'link', name: '', url: '', description: '', icon: '', color: '', group: 'Links', hidden: false, own_hidden: false, state: null,
  own: { name: '', url: '', description: '', icon: '', color: '', group: 'Links' },
}

function TileDialog({ tile, d, onDone, onClose }: { tile: DashboardTile | null; d: Draft; onDone: (t: DashboardTile) => void; onClose: () => void }) {
  const from = tile ?? NEW, link = from.kind === 'link'
  // an own value that nobody changed stands in the field as its placeholder: empty = what Proxer says
  const [t, setT] = useState(() => (link ? from : { ...from, name: from.name === from.own.name ? '' : from.name, url: from.url === from.own.url ? '' : from.url }))
  const set = (p: Partial<DashboardTile>) => setT((now) => ({ ...now, ...p }))
  const wrong = urlProblem(t.url)
  const done = (e: FormEvent) => {
    e.preventDefault()
    const name = t.name.trim() || t.own.name, url = t.url.trim() || t.own.url
    onDone({ ...t, id: t.id || linkId(name, d.tiles.map((x) => x.id)), name, url, description: t.description.trim(), group: t.group.trim() || t.own.group })
  }
  const preview = { ...t, name: t.name || t.own.name }
  return (
    <Modal className="narrow" title={tile ? `Edit ${from.name}` : 'Add a link'} onClose={onClose}>
      <form className="stack" onSubmit={done}>
        <Field label="Name"><input value={t.name} maxLength={80} required={link} placeholder={t.own.name} onChange={(e) => set({ name: e.target.value })} /></Field>
        <Field label="Address" hint={wrong ? <span className="bad-text">{wrong}</span> : link ? undefined : 'Empty: the one Proxer knows'}>
          <input value={t.url} maxLength={2000} required={link} inputMode="url" placeholder={t.own.url || 'https://photos.lab.example'} onChange={(e) => set({ url: e.target.value })} />
        </Field>
        <Field label="Description"><input value={t.description} maxLength={200} onChange={(e) => set({ description: e.target.value })} /></Field>
        <Field label="Group" hint="An existing one or a new name"><input value={t.group} maxLength={60} list="sd-groups" onChange={(e) => set({ group: e.target.value })} /></Field>
        <datalist id="sd-groups">{d.groups.map((g) => <option key={g} value={g} />)}</datalist>
        <Field label="Colour"><select value={t.color} onChange={(e) => set({ color: e.target.value })}>
          <option value="">By what it is</option>{DASHBOARD_COLORS.map((c) => <option key={c} value={c}>{c}</option>)}
        </select></Field>
        <div className="field" role="group" aria-label="Icon"><span className="field-label">Icon</span>
          <div className="icon-picker">
            <button type="button" className={t.icon ? '' : 'active'} aria-pressed={!t.icon} title="By what it is" aria-label="By what it is" onClick={() => set({ icon: '' })}><Mark t={{ ...preview, icon: '' }} size={14} /></button>
            {ICON_NAMES.map((n) => <button key={n} type="button" className={t.icon === n ? 'active' : ''} aria-pressed={t.icon === n} title={n} aria-label={n} onClick={() => set({ icon: n })}><Icon name={n} /></button>)}
          </div>
        </div>
        {link && <p className="muted small">A link has no state. To see whether it answers, <a href="#/integrations/new/web">watch the address as an external service</a> instead.</p>}
        <div className="row gap modal-foot"><span className="grow" />
          <button type="button" onClick={onClose}>Cancel</button><button className="primary" disabled={!!wrong}>{tile ? 'Done' : 'Add'}</button>
        </div>
      </form>
    </Modal>
  )
}

// --- kiosk --------------------------------------------------------------------------------------------------
function Clock() {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => { const t = window.setInterval(() => setNow(new Date()), 1000); return () => window.clearInterval(t) }, [])
  return (
    <div className="sd-clock">
      <time className="sd-time">{now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
      <span className="muted">{now.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' })}</span>
    </div>
  )
}

/** The dashboard alone, for a tab or a screen of its own: the shell leaves out everything around it. */
export function Kiosk() {
  const { data, error } = useDashboard()
  return <Screen data={data} error={error} />
}

/** The same behind the lasting link. A new version of Proxer comes with a restart: the page then loads itself again. */
export function SharedKiosk({ link }: { link: string }) {
  const [data, setData] = useState<DashboardReport | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let stop = false, instance: string | undefined
    const load = () => api.sharedDashboard(link).then((r) => {
      if (stop) return
      if (instance && instance !== r.instance) { reloadApp(); return }
      instance = r.instance
      setData(reportOf(r)); setError(null)
    }, (e) => {
      if (stop) return
      if (e instanceof ApiError && e.status === 401) setData(null)  // switched off: nothing stays on the screen
      setError((e as Error).message)
    })
    void load()
    const look = () => { if (!document.hidden) void load() }
    const timer = window.setInterval(look, POLL_MS)
    document.addEventListener('visibilitychange', look)
    return () => { stop = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', look) }
  }, [link])
  return <Shared.Provider value><Screen data={data} error={error} /></Shared.Provider>
}

function Screen({ data, error }: { data: DashboardReport | null; error: string | null }) {
  const shared = useContext(Shared)
  const [q, setQ] = useState('')
  const [theme, toggle] = useTheme()
  const [full, setFull] = useState(false)
  useEffect(() => {
    const on = () => setFull(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', on)
    return () => document.removeEventListener('fullscreenchange', on)
  }, [])
  const title = data?.title || 'Dashboard'
  useEffect(() => { const old = document.title; document.title = title; return () => { document.title = old } }, [title])
  if (!data) return error ? <ErrorBox error={error} /> : <PageSkeleton title="Dashboard" />
  const d = draftOf(data)
  const label = theme === 'dark' ? 'Switch to light' : 'Switch to dark', fullLabel = full ? 'Leave full screen' : 'Full screen'
  return (
    <>
      <header className="sd-top">
        <div><h1>{title}</h1><Facts tiles={data.tiles} /></div>
        <Clock />
      </header>
      {error && <p className="warn-text" role="status">Proxer does not answer. What you see is from {new Date(data.checked * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.</p>}
      <div className="toolbar"><Find q={q} setQ={setQ} d={d} /><span className="grow" />
        <button className="icon-btn" onClick={toggle} title={label} aria-label={label}><Icon name={theme === 'dark' ? 'sun' : 'moon'} size={18} /></button>
        {document.fullscreenEnabled && <button className="icon-btn" title={fullLabel} aria-label={fullLabel}
          onClick={() => { void (full ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {}) }}><Icon name="screen" size={18} /></button>}
        {!shared && <a className="icon-btn" href="#/dashboard" title="Open Proxer" aria-label="Open Proxer"><Icon name="settings" size={18} /></a>}
      </div>
      <Board d={d} checked={data.checked} q={q} />
    </>
  )
}
