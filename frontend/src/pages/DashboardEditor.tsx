/** Arranging the dashboard: things are dragged and pulled larger on the board itself, in the looks they will have. */
import { useEffect, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent, type PointerEvent as Pointer } from 'react'
import { api } from '../api'
import { closeGaps, COLUMNS, GAP, HEADING, headingOf, isHeading, move, places, reading, resize, ROW, rows, together } from '../board'
import { Canvas, cellOf, Mark, spot, Thing, useWidth } from '../components/Board'
import { Icon, ICON_NAMES } from '../components/icons'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { ErrorBox, Field, Modal } from '../components/ui'
import { useDirtyGuard } from '../router'
import { addHeading, addWidget, configOf, draftOf, laid, linkId, put, renameGroup, shortUrl, takeOff, THEMES, urlProblem, WIDGETS, type Draft } from '../serviceDashboard'
import { DASHBOARD_COLORS, WIDGET_KINDS, type DashboardReport, type DashboardTile, type DashboardWidget, type Place } from '../types'

type Panel = 'add' | 'look' | null
type Dialog = { tile: DashboardTile | null } | { widget: DashboardWidget } | { group: string }
/** A thing that is being dragged or pulled: where it started, and how far the pointer went. */
type Held = { id: string; how: 'move' | 'size'; from: Place[]; x: number; y: number; dx: number; dy: number }
const KEPT = 50  // steps that can be undone

export default function DashboardEditor({ data, onClose }: { data: DashboardReport; onClose: (saved?: DashboardReport) => void }) {
  const [start] = useState(() => draftOf(data))
  const [past, setPast] = useState<Draft[]>([])
  const [d, setD] = useState(start)
  const [panel, setPanel] = useState<Panel>(null)
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fresh, setFresh] = useState<string | null>(null)  // just added: brought into sight
  const dirty = d !== start
  const leave = useDirtyGuard(dirty)
  const change = (next: Draft) => { if (next !== d) { setPast([...past.slice(-KEPT + 1), d]); setD(next) } }
  const undo = () => { const last = past.at(-1); if (last) { setD(last); setPast(past.slice(0, -1)) } }
  const save = async () => {
    setSaving(true); setError(null)
    try { const r = await api.saveDashboard(configOf(d, data.config)); leave(); onClose(r) }
    catch (e) { setError((e as Error).message); setSaving(false) }
  }
  useEffect(() => { if (fresh) document.querySelector(`[data-id="${CSS.escape(fresh)}"]`)?.scrollIntoView?.({ block: 'center', behavior: 'smooth' }) }, [fresh])
  const added = ([next, id]: [Draft, string]) => { change(next); setFresh(id) }
  const toggle = (p: Panel) => setPanel(panel === p ? null : p)
  return (
    <>
      <div className="page-head">
        <div><h1>Edit the dashboard</h1><p>Drag things to where they belong and pull the corner to resize. With the keyboard: arrow keys, with Shift for the size.</p></div>
        <div className="row gap wrap">
          <button onClick={undo} disabled={!past.length}><Icon name="history" />Undo</button>
          <button onClick={() => toggle('look')} aria-expanded={panel === 'look'}><Icon name="image" />Theme</button>
          <button onClick={() => toggle('add')} aria-expanded={panel === 'add'}><Icon name="plus" />Add</button>
        </div>
      </div>
      {panel === 'look' && <LookPanel d={d} change={change} onClose={() => setPanel(null)} />}
      {panel === 'add' && <AddPanel d={d} data={data} onClose={() => setPanel(null)} onWidget={(k) => { const [next, id] = addWidget(d, k); added([next, id]); if (k === 'note') setDialog({ widget: next.widgets.at(-1)! }) }}
        onHeading={() => { const [next, id] = addHeading(d); added([next, id]); setDialog({ group: id.slice(HEADING.length) }) }} onLink={() => setDialog({ tile: null })} onShow={(t) => { change(put(d, { ...t, hidden: false })); setFresh(t.id) }} />}
      <Canvas theme={d.theme} accent={d.accent} className="editing"><EditBoard d={d} data={data} change={change} open={setDialog} /></Canvas>
      <ErrorBox error={error} />
      <div className="save-bar">
        <span className="grow muted small">{dirty ? 'Unsaved changes' : 'No changes'}</span>
        <button onClick={() => { leave(); onClose() }}>Cancel</button>
        <button className="primary" disabled={!dirty || saving} onClick={save}>{saving ? 'Saving…' : 'Save'}</button>
      </div>
      {dialog && 'tile' in dialog && <TileDialog tile={dialog.tile} d={d} onClose={() => setDialog(null)} onDone={(t) => { change(put(d, t)); if (!dialog.tile) setFresh(t.id); setDialog(null) }} />}
      {dialog && 'widget' in dialog && <WidgetDialog w={dialog.widget} onClose={() => setDialog(null)} onDone={(w) => { change({ ...d, widgets: d.widgets.map((x) => (x.id === w.id ? w : x)) }); setDialog(null) }} />}
      {dialog && 'group' in dialog && <GroupDialog name={dialog.group} onClose={() => setDialog(null)} onDone={(to) => { change(renameGroup(d, dialog.group, to)); setDialog(null) }} />}
    </>
  )
}

// --- the board, with handles --------------------------------------------------------------------------------
function EditBoard({ d, data, change, open }: { d: Draft; data: DashboardReport; change: (d: Draft) => void; open: (x: Dialog) => void }) {
  const [ref, width] = useWidth<HTMLDivElement>()
  const [held, setHeld] = useState<Held | null>(null)
  const [said, setSaid] = useState('')
  const now = places(d), cell = cellOf(width, COLUMNS, 1), step = ROW + GAP
  const target = (h: Held) => {
    const one = h.from.find((p) => p.id === h.id)!, x = Math.round(h.dx / cell), y = Math.round(h.dy / step)
    return h.how === 'move' ? move(h.from, h.id, one.x + x, one.y + y) : resize(h.from, h.id, one.w + x, one.h + y)
  }
  const list = held ? target(held) : now
  const along = held?.how === 'move' ? together(held.from, held.id) : []
  const name = (id: string) => isHeading(id) ? id.slice(HEADING.length) : (d.tiles.find((t) => t.id === id)?.name ?? (() => { const w = d.widgets.find((x) => x.id === id); return w ? w.title || WIDGETS[w.kind].name : id })())

  const take = (e: Pointer, id: string, how: Held['how']) => {
    // a finger scrolls the page: it drags by the handle only
    if (e.button !== 0 || (how === 'move' && e.pointerType === 'touch' && !(e.target as Element).closest('.sd-grip')) || (e.target as Element).closest('.row-menu')) return
    e.preventDefault(); e.stopPropagation()
    focus.current = id;
    (e.currentTarget as HTMLElement).closest<HTMLElement>('[data-id]')?.focus({ preventScroll: true })
    setHeld({ id, how, from: now, x: e.clientX, y: e.clientY + window.scrollY, dx: 0, dy: 0 })
  }
  // The window hears the pointer, wherever it goes and whatever is drawn anew; Escape puts the thing back
  const holding = held !== null
  const latest = useRef<{ drag: (e: PointerEvent) => void; drop: () => void }>({ drag: () => {}, drop: () => {} })
  useEffect(() => {
    latest.current = {
      drag: (e) => { if (held) setHeld({ ...held, dx: e.clientX - held.x, dy: e.clientY + window.scrollY - held.y }) },
      drop: () => {
        if (!held) return
        const to = target(held)
        setHeld(null)
        if (to !== held.from) change(laid(d, to))
      },
    }
  })
  useEffect(() => {
    if (!holding) return
    const drag = (e: PointerEvent) => latest.current.drag(e), drop = () => latest.current.drop(), back = () => setHeld(null)
    const key = (e: globalThis.KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); back() } }
    window.addEventListener('pointermove', drag); window.addEventListener('pointerup', drop); window.addEventListener('pointercancel', back); window.addEventListener('keydown', key, true)
    return () => { window.removeEventListener('pointermove', drag); window.removeEventListener('pointerup', drop); window.removeEventListener('pointercancel', back); window.removeEventListener('keydown', key, true) }
  }, [holding])
  // the board is in reading order, so a thing that was moved can lose the focus with its place in the page
  const focus = useRef<string | null>(null)
  useEffect(() => {
    if (focus.current && document.activeElement === document.body) document.querySelector<HTMLElement>(`[data-id="${CSS.escape(focus.current)}"]`)?.focus({ preventScroll: true })
  }, [d.layout])

  const edit = (id: string) => {
    const t = d.tiles.find((x) => x.id === id), w = d.widgets.find((x) => x.id === id)
    if (isHeading(id)) open({ group: id.slice(HEADING.length) })
    else if (t) open({ tile: t })
    else if (w) open({ widget: w })
  }
  const keys = (e: KeyboardEvent, p: Place) => {
    if (e.target !== e.currentTarget) return
    const by = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key]
    if (by) {
      e.preventDefault()
      const to = e.shiftKey ? resize(now, p.id, p.w + by[0], p.h + by[1]) : move(now, p.id, p.x + by[0], p.y + by[1])
      const at = to.find((x) => x.id === p.id)!
      setSaid(to === now ? 'It cannot go further' : e.shiftKey ? `${name(p.id)}: ${at.w} columns wide, ${at.h} rows high` : `${name(p.id)}: column ${at.x + 1}, row ${at.y + 1}`)
      if (to !== now) change(laid(d, to))
    } else if (e.key === 'Enter') { e.preventDefault(); edit(p.id) }
    else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); change(takeOff(d, p.id)) }
  }
  const entries = (p: Place): MenuEntry[] => {
    const tile = d.tiles.find((t) => t.id === p.id)
    const size = (label: string, w: number, h: number): MenuEntry[] => (p.w === w && p.h === h ? [] : [{ label, icon: 'grid', onPick: () => change(laid(d, resize(now, p.id, w, h))) }])
    return [
      { label: isHeading(p.id) ? 'Rename…' : 'Edit…', icon: 'edit', onPick: () => edit(p.id) },
      ...(isHeading(p.id) ? size('Full width', COLUMNS, 1) : tile ? [...size('Small', 1, 2), ...size('Normal', 3, 2), ...size('Large', 3, 4)] : [...size('Small', 3, 2), ...size('Tall', 3, 4), ...size('Wide', 6, 4)]),
      tile && tile.kind !== 'link' ? { label: 'Hide', icon: 'eye', onPick: () => change(takeOff(d, p.id)) } : { label: 'Remove', icon: 'trash', onPick: () => change(takeOff(d, p.id)) },
    ]
  }
  const far = (p: Place): CSSProperties | undefined => {
    if (held?.how !== 'move' || !along.includes(p.id)) return undefined
    const from = held.from.find((x) => x.id === p.id)!
    return { transform: `translate(${held.dx + (from.x - p.x) * cell}px, ${held.dy + (from.y - p.y) * step}px)` }
  }
  const order = held ? reading(held.from).map((p) => list.find((x) => x.id === p.id)!) : reading(list)
  if (!now.length) return <p className="muted">Nothing is on the board. Add a service, a widget or a link.</p>
  return (
    <div className="sd-scroll">
      <div ref={ref} className={`sd-board sd-editing${held ? ' holding' : ''}`} style={{ '--cols': COLUMNS, '--rows': rows(list) + 3, '--u': 1 } as CSSProperties}>
        {held && list.filter((p) => p.id === held.id || along.includes(p.id)).map((p) => <div key={`to ${p.id}`} className="sd-at sd-target" style={spot(p)} />)}
        {order.map((p) => (
          <div key={p.id} data-id={p.id} className={`sd-at sd-handle${along.includes(p.id) || held?.id === p.id ? ' held' : ''}${isHeading(p.id) ? ' heading' : ''}`} style={{ ...spot(p), ...far(p) }} tabIndex={0} role="group"
            aria-label={`${name(p.id)}, column ${p.x + 1}, row ${p.y + 1}`} aria-describedby="sd-how"
            onPointerDown={(e) => take(e, p.id, 'move')} onFocus={(e) => { if (e.target === e.currentTarget) focus.current = p.id }} onKeyDown={(e) => keys(e, p)} onDoubleClick={() => edit(p.id)}>
            <div className="sd-inert" inert><Thing p={p} d={d} data={data.data} checked={data.checked} width={p.w * cell - GAP} /></div>
            <span className="sd-grip" aria-hidden="true"><Icon name="grid" size={14} /></span>
            <RowMenu of={name(p.id)} entries={entries(p)} />
            <span className="sd-pull" aria-hidden="true" onPointerDown={(e) => take(e, p.id, 'size')} />
          </div>
        ))}
      </div>
      <p id="sd-how" className="sr-only">Arrow keys move it, with Shift they change its size. Enter edits it, Delete takes it off the board.</p>
      <p className="sr-only" role="status">{said}</p>
      <div className="row gap wrap sd-board-tools">
        <button onClick={() => change({ ...d, layout: closeGaps(now) })}><Icon name="up" />Close gaps</button>
        <button disabled={!d.layout.length} onClick={() => change({ ...d, layout: [] })}><Icon name="grid" />Arrange by group</button>
      </div>
    </div>
  )
}

// --- the panels ---------------------------------------------------------------------------------------------
function PanelBox({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return <section className="card sd-panel" aria-label={title}><div className="card-head"><h2>{title}</h2><button className="icon-btn" onClick={onClose} aria-label="Close" title="Close"><Icon name="x" /></button></div>{children}</section>
}

const SAMPLE = [['cloud', 'teal'], ['photo', 'pink'], ['server', 'amber']]
function LookPanel({ d, change, onClose }: { d: Draft; change: (d: Draft) => void; onClose: () => void }) {
  const accents = THEMES.find((t) => t.id === d.theme)?.accent !== false
  return (
    <PanelBox title="Theme" onClose={onClose}>
      <div className="sd-themes" role="group" aria-label="Theme">
        {THEMES.map((t) => (
          <button key={t.id} type="button" aria-pressed={d.theme === t.id} onClick={() => change({ ...d, theme: t.id })}>
            <Canvas theme={t.id} accent={t.accent === false ? '' : d.accent} className="sample">{SAMPLE.map(([icon, hue]) => <span key={icon} className={`sd-tile c-${hue}`}><span className="sd-logo drawn"><Icon name={icon} size={20} /></span></span>)}</Canvas>
            <span>{t.name}</span>
          </button>
        ))}
      </div>
      <div className="sd-panel-row">
        <Field label="Title"><input key={d.title} defaultValue={d.title} maxLength={80} placeholder="Dashboard" onBlur={(e) => { if (e.target.value !== d.title) change({ ...d, title: e.target.value }) }} /></Field>
        {accents && (
          <div className="field" role="group" aria-label="Accent colour"><span className="field-label">Accent colour</span>
            <div className="sd-accents">
              <button type="button" aria-pressed={!d.accent} onClick={() => change({ ...d, accent: '' })}>Of the theme</button>
              {DASHBOARD_COLORS.map((c) => <button key={c} type="button" className={`sd-dot c-${c}`} aria-pressed={d.accent === c} title={c} aria-label={c} onClick={() => change({ ...d, accent: c })} />)}
            </div>
          </div>
        )}
        <label className="check sd-check"><input type="checkbox" checked={d.logos} onChange={(e) => change({ ...d, logos: e.target.checked })} /><span>Find logos by themselves<span className="field-hint">Proxer asks a public collection for them by name, and the services for their own icon</span></span></label>
      </div>
    </PanelBox>
  )
}

function AddPanel({ d, data, onClose, onWidget, onHeading, onLink, onShow }: {
  d: Draft; data: DashboardReport; onClose: () => void; onWidget: (k: DashboardWidget['kind']) => void; onHeading: () => void; onLink: () => void; onShow: (t: DashboardTile) => void
}) {
  const away = d.tiles.filter((t) => t.hidden)
  return (
    <PanelBox title="Add to the dashboard" onClose={onClose}>
      <div className="row gap wrap"><button onClick={onLink}><Icon name="link" />A link</button><button onClick={onHeading}><Icon name="line" />A heading</button></div>
      <h3>Widgets</h3>
      <div className="sd-picks">
        {WIDGET_KINDS.map((k) => {
          const w = WIDGETS[k], says = data.data[k]
          return (
            <button key={k} type="button" className={`c-${w.hue}`} onClick={() => onWidget(k)}>
              <Icon name={w.icon} size={18} /><span><strong>{w.name}</strong><span className="muted small">{w.text}</span></span>
              {says?.value !== undefined && <span className="sd-pick-now">{says.value}{says.unit === '%' ? '%' : ''}</span>}
            </button>
          )
        })}
      </div>
      {away.length > 0 && <>
        <h3>Services that are not shown</h3>
        <div className="sd-picks">
          {away.map((t) => <button key={t.id} type="button" onClick={() => onShow(t)}><Mark t={t} /><span><strong>{t.name}</strong><span className="muted small">{t.url ? shortUrl(t.url) : 'no web address'}</span></span></button>)}
        </div>
      </>}
    </PanelBox>
  )
}

// --- the dialogs --------------------------------------------------------------------------------------------
const Apart = ({ on, set }: { on: boolean; set: (on: boolean) => void }) => (
  <label className="check sd-check"><input type="checkbox" checked={!on} onChange={(e) => set(!e.target.checked)} /><span>Show it behind the lasting link<span className="field-hint">That link needs no login</span></span></label>
)

function GroupDialog({ name, onDone, onClose }: { name: string; onDone: (to: string) => void; onClose: () => void }) {
  const [text, setText] = useState(name)
  return (
    <Modal className="narrow" title="Heading" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); onDone(text) }}>
        <Field label="Name" hint="The name of another group puts both together"><input value={text} maxLength={60} required onFocus={(e) => e.target.select()} onChange={(e) => setText(e.target.value)} /></Field>
        <div className="row gap modal-foot"><span className="grow" /><button type="button" onClick={onClose}>Cancel</button><button className="primary">Done</button></div>
      </form>
    </Modal>
  )
}

function WidgetDialog({ w, onDone, onClose }: { w: DashboardWidget; onDone: (w: DashboardWidget) => void; onClose: () => void }) {
  const [now, setNow] = useState(w), note = w.kind === 'note'
  return (
    <Modal className="narrow" title={WIDGETS[w.kind].name} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); onDone({ ...now, title: now.title.trim(), text: now.text.trim() }) }}>
        {w.kind !== 'clock' && <Field label="Title"><input value={now.title} maxLength={80} placeholder={note ? '' : WIDGETS[w.kind].name} onChange={(e) => setNow({ ...now, title: e.target.value })} /></Field>}
        {note && <Field label="Text"><textarea rows={5} value={now.text} maxLength={2000} onChange={(e) => setNow({ ...now, text: e.target.value })} /></Field>}
        <Apart on={now.signed_in_only} set={(on) => setNow({ ...now, signed_in_only: on })} />
        <div className="row gap modal-foot"><span className="grow" /><button type="button" onClick={onClose}>Cancel</button><button className="primary">Done</button></div>
      </form>
    </Modal>
  )
}

/** Logos by name, asked while somebody types. */
function LogoPicker({ now, onPick }: { now: string; onPick: (name: string) => void }) {
  const [q, setQ] = useState('')
  const [got, setGot] = useState<{ q: string; ready: boolean; names: string[] } | null>(null)
  const wait = useRef<number | undefined>(undefined), latest = useRef('')
  const look = (text: string) => {
    setQ(text); latest.current = text
    window.clearTimeout(wait.current)
    if (text.trim()) wait.current = window.setTimeout(() => { const say = (r: { ready: boolean; names: string[] }) => { if (latest.current === text) setGot({ q: text, ...r }) }; api.dashboardLogos(text.trim()).then(say, () => say({ ready: false, names: [] })) }, 250)
  }
  useEffect(() => () => window.clearTimeout(wait.current), [])
  const names = q.trim() ? got?.names ?? [] : now ? [now] : []
  return (
    <div className="stack">
      <Field label="Logo" hint={q.trim() && got?.q === q && !names.length ? got.ready ? 'No logo has this name' : 'The list of logos could not be loaded yet' : undefined}>
        <input type="search" value={q} placeholder="Search, for example jellyfin" onChange={(e) => look(e.target.value)} />
      </Field>
      {names.length > 0 && <div className="sd-logo-picks">{names.slice(0, 24).map((n) => <button key={n} type="button" aria-pressed={n === now} title={n} aria-label={n} onClick={() => onPick(n)}><img src={`/api/dashboard/logos/${n}`} alt="" loading="lazy" /></button>)}</div>}
    </div>
  )
}

const NEW: DashboardTile = {
  id: '', kind: 'link', name: '', url: '', description: '', icon: '', color: '', group: 'Links', hidden: false, own_hidden: false, signed_in_only: false, state: null, logo: null,
  own: { name: '', url: '', description: '', icon: '', color: '', group: 'Links' },
}

function TileDialog({ tile, d, onDone, onClose }: { tile: DashboardTile | null; d: Draft; onDone: (t: DashboardTile) => void; onClose: () => void }) {
  const from = tile ?? NEW, link = from.kind === 'link'
  // an own value that nobody changed stands in the field as its placeholder: empty = what Proxer says
  const [t, setT] = useState(() => (link ? from : { ...from, name: from.name === from.own.name ? '' : from.name, url: from.url === from.own.url ? '' : from.url }))
  const set = (p: Partial<DashboardTile>) => setT((now) => ({ ...now, ...p }))
  const wrong = urlProblem(t.url), logo = t.icon.startsWith('logo:') ? t.icon.slice(5) : ''
  const done = (e: FormEvent) => {
    e.preventDefault()
    const name = t.name.trim() || t.own.name, url = t.url.trim() || t.own.url
    onDone({ ...t, id: t.id || linkId(name, d.tiles.map((x) => x.id)), name, url, description: t.description.trim(), group: t.group.trim() || t.own.group, logo: iconLogo(t, from) })
  }
  return (
    <Modal className="narrow" title={tile ? `Edit ${from.name}` : 'Add a link'} onClose={onClose}>
      <form className="stack" onSubmit={done}>
        <Field label="Name"><input value={t.name} maxLength={80} required={link} placeholder={t.own.name} onChange={(e) => set({ name: e.target.value })} /></Field>
        <Field label="Address" hint={wrong ? <span className="bad-text">{wrong}</span> : link ? undefined : 'Empty: the one Proxer knows'}>
          <input value={t.url} maxLength={2000} required={link} inputMode="url" placeholder={t.own.url || 'https://photos.lab.example'} onChange={(e) => set({ url: e.target.value })} />
        </Field>
        <Field label="Description"><input value={t.description} maxLength={200} placeholder={t.url || t.own.url ? shortUrl(t.url || t.own.url).split('/')[0] : ''} onChange={(e) => set({ description: e.target.value })} /></Field>
        {!d.layout.some((p) => p.id === headingOf(t.group)) && <Field label="Group"><input value={t.group} maxLength={60} list="sd-groups" onChange={(e) => set({ group: e.target.value })} /></Field>}
        <datalist id="sd-groups">{d.groups.map((g) => <option key={g} value={g} />)}</datalist>
        <LogoPicker now={logo} onPick={(n) => set({ icon: n === logo ? '' : `logo:${n}` })} />
        <details open={!!t.icon && !logo}>
          <summary>Use an icon instead</summary>
          <div className="icon-picker" role="group" aria-label="Icon">
            <button type="button" className={t.icon ? '' : 'active'} aria-pressed={!t.icon} title="Its logo" aria-label="Its logo" onClick={() => set({ icon: '' })}><Icon name="auto" /></button>
            {ICON_NAMES.map((n) => <button key={n} type="button" className={t.icon === n ? 'active' : ''} aria-pressed={t.icon === n} title={n} aria-label={n} onClick={() => set({ icon: n })}><Icon name={n} /></button>)}
          </div>
        </details>
        <Field label="Colour"><select value={t.color} onChange={(e) => set({ color: e.target.value })}>
          <option value="">By the logo</option>{DASHBOARD_COLORS.map((c) => <option key={c} value={c}>{c}</option>)}
        </select></Field>
        <Apart on={t.signed_in_only} set={(on) => set({ signed_in_only: on })} />
        {link && <p className="muted small">A link has no state. To see whether it answers, <a href="#/integrations/new/web">watch the address as an external service</a> instead.</p>}
        <div className="row gap modal-foot"><span className="grow" />
          <button type="button" onClick={onClose}>Cancel</button><button className="primary" disabled={!!wrong}>{tile ? 'Done' : 'Add'}</button>
        </div>
      </form>
    </Modal>
  )
}

/** The logo to show until the board was saved and Proxer says which one it is. */
function iconLogo(t: DashboardTile, from: DashboardTile): DashboardTile['logo'] {
  if (t.icon === from.icon) return from.logo
  const name = t.icon.startsWith('logo:') ? t.icon.slice(5) : ''
  return name ? { light: name, dark: name, hue: '', plate: [] } : null
}
