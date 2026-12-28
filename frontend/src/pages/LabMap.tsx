import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { onWrite, seen } from '../answers'
import { api } from '../api'
import { appHref } from '../apps'
import { Icon } from '../components/icons'
import { connectionLook, IconTile, KIND_LOOK, ModIcon } from '../components/looks'
import { MapViews } from '../components/Views'
import { Empty, ErrorBox, Led, PageSkeleton } from '../components/ui'
import { backupsOf, causeOf, layout, neededBy, needsLook, needsOf, quiet, route, stateOf, stateText, type Box, type Line, type Sheet, type Spot } from '../labmap'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { useActiveRuns } from '../runs'
import type { MapLink, MapPart, MapReport } from '../types'

const IDLE_MS = 10_000, GOING_MS = 5_000
const KIND = { vm: 'Virtual machine', container: 'Container', host: 'Physical host' }
const ROLE = { proxy: 'Proxy', dns: 'DNS', nas: 'NAS', backup: 'Backup', other: '' }
const UNREAD = { service: 'The connection', machine: 'The machine', app: 'The app', job: 'The job', baseline: 'The' }

/** The map, asked again every few seconds, sooner while something happens, and at once after a write and when a run starts or ends. */
function useMap(going: string) {
  const [data, setData] = useState(() => seen<MapReport>('/api/map'))
  const [fresh, setFresh] = useState<ReadonlySet<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const last = useRef(data)
  const again = useRef<() => void>(() => {})
  useEffect(() => {
    let timer: number | undefined, gone = false, pending = false, missed = false
    const plan = () => {
      const busy = !!last.current && Object.values(last.current.states).some((s) => s.state === 'busy')
      window.clearTimeout(timer)
      timer = window.setTimeout(ask, busy ? GOING_MS : IDLE_MS)
    }
    const ask = () => {
      window.clearTimeout(timer)
      if (document.hidden) return  // asked again as soon as somebody looks
      if (pending) { missed = true; return }  // that answer can be from before what happened now
      pending = true
      api.map().then((now) => {
        if (gone) return
        if (last.current) {
          const before = new Set(last.current.parts.map((p) => p.id))
          const added = now.parts.filter((p) => !before.has(p.id)).map((p) => p.id)
          if (added.length) setFresh(new Set(added))
        }
        last.current = now
        setData(now); setError(null)
      }, (e) => { if (!gone) setError((e as Error).message) }).finally(() => {
        pending = false
        if (gone) return
        if (missed) { missed = false; ask() } else plan()
      })
    }
    again.current = ask
    const seenAgain = () => { if (!document.hidden) ask() }
    document.addEventListener('visibilitychange', seenAgain)
    const off = onWrite(ask)
    ask()
    return () => { gone = true; window.clearTimeout(timer); off(); document.removeEventListener('visibilitychange', seenAgain) }
  }, [])
  const known = useRef(going)
  useEffect(() => { if (known.current !== going) { known.current = going; again.current() } }, [going])
  return { data, fresh, error }
}

const Mark = ({ p, size = 14 }: { p: MapPart; size?: number }) =>
  p.kind === 'app' ? <ModIcon m={{ id: p.set, category: p.category ?? '', icon: p.icon ?? '' }} size={size} />
    : <IconTile size={size} look={p.kind === 'machine' ? KIND_LOOK[(p.type ?? 'vm') as keyof typeof KIND_LOOK] : p.kind === 'database' ? ['database', 'purple'] : connectionLook(p.capabilities ?? [])} />

const kindOf = (p: MapPart) => (p.kind === 'machine' ? KIND[(p.type ?? 'vm') as keyof typeof KIND] : p.kind === 'app' ? 'App' : p.kind === 'database' ? 'Database' : ROLE[p.role ?? 'other'] || p.label || 'Service')

function pageOf(p: MapPart, all: MapPart[]): [href: string, label: string] | null {
  if (p.kind === 'app') return [appHref(p.id.slice('app:'.length)), 'Open the app']
  if (p.kind === 'service') return [`#/integrations/${encodeURIComponent(p.id.slice('service:'.length))}`, 'Open the connection']
  if (p.kind === 'database') return p.machine ? [machineHref(p.machine, all.find((m) => m.kind === 'machine' && m.name === p.machine)?.type as keyof typeof KIND), 'Open the machine'] : null
  return p.kind === 'machine' ? [machineHref(p.name, p.type as keyof typeof KIND), 'Open the machine'] : null
}

/** What every part on the map gets to draw itself. */
type View = { r: MapReport; names: Map<string, string>; picked: string | null; lit: ReadonlySet<string> | null; fresh: ReadonlySet<string>; pick: (id: string, keyboard: boolean) => void }

function Part({ p, view: { r, names, picked, lit, pick }, outer }: { p: MapPart; view: View; outer?: boolean }) {
  const s = stateOf(r, p.id)
  // the lines as words: for screen readers, and for a small screen, which has no lines
  const needs = r.connections.filter((c) => c.from === p.id && c.kind !== 'backup' && c.kind !== 'dns' && (c.kind !== 'runs-on' || outer)).map((c) => `${names.get(c.to)}`)
  return (
    <button type="button" data-id={p.id} className={`map-p${outer ? ' map-out' : ''}${lit && !lit.has(p.id) ? ' dim' : ''}`} aria-pressed={picked === p.id} onClick={(e) => pick(p.id, e.detail === 0)}>
      <Mark p={p} />
      <span>
        {outer ? <small>{kindOf(p)}</small> : <span className="sr-only">{kindOf(p)} </span>}
        <b>{p.name}</b>
        <span className={`mrow-state ${s.state}`}><Led tone={s.state} /><span>{stateText(s, r.checked)}</span></span>
        {needs.length > 0 && <span className="needs-word">needs {[...new Set(needs)].join(', ')}</span>}
      </span>
    </button>
  )
}

function Machine({ box, view }: { box: Box; view: View }) {
  return (
    <div className={`map-m${view.fresh.has(box.machine.id) ? ' map-new' : ''}`} data-box role="group" aria-label={box.machine.name}>
      <Part p={box.machine} view={view} />
      {box.items.length > 0 && <div className="map-apps">{box.items.map((p) => <Part key={p.id} p={p} view={view} />)}</div>}
    </div>
  )
}

function NodeSheet({ s, view, open, toggle }: { s: Sheet; view: View; open: boolean; toggle: (open: boolean) => void }) {
  const state = s.node && stateOf(view.r, s.node.id)
  return (
    <section className="card map-node" aria-label={s.title}>
      <header>{state && <Led tone={state.state} label={state.text} />}<h2>{s.title}</h2>{s.sub}{state && needsLook(state) && <span className={`${state.state}-text`}>{state.text}</span>}</header>
      {s.boxes.map((b) => <Machine key={b.machine.id} box={b} view={view} />)}
      {s.loose.map((p) => <div key={p.id} className="map-m map-single" data-box><Part p={p} view={view} /></div>)}
      {s.idle.length > 0 && (
        <details open={open} onToggle={(e) => toggle(e.currentTarget.open)}>
          <summary>{s.idle.length} {s.idle.length === 1 ? 'machine' : 'machines'} without apps</summary>
          {open && <div className="map-idle">{s.idle.map((b) => <Machine key={b.machine.id} box={b} view={view} />)}</div>}
        </details>
      )}
    </section>
  )
}

/** The lines, measured after every draw and whenever the map changes its size. */
function Lines({ map, r, on, redraw }: { map: RefObject<HTMLDivElement | null>; r: MapReport; on: ReadonlySet<MapLink>; redraw: string }) {
  const [lines, setLines] = useState<Line[]>([])
  const measure = useCallback(() => {
    const el = map.current, sheet = el?.querySelector('.map-node')
    if (!el || !sheet) return setLines((old) => (old.length ? [] : old))
    const o = el.getBoundingClientRect(), edge = sheet.getBoundingClientRect()
    const spots = new Map<string, Spot>()
    for (const e of el.querySelectorAll<HTMLElement>('[data-id]')) {
      const own = e.getBoundingClientRect(), box = e.closest('[data-box]')?.getBoundingClientRect() ?? own
      if (own.height) spots.set(e.dataset.id!, { left: box.left - o.left, right: box.right - o.left, y: own.top - o.top + own.height / 2 })
    }
    const next = route(r, spots, { left: edge.left - o.left, right: edge.right - o.left })
    setLines((old) => (old.length === next.length && old.every((l, i) => l.d === next[i].d && l.link === next[i].link) ? old : next))
  }, [map, r])
  useLayoutEffect(measure, [measure, redraw])
  useEffect(() => {
    if (!map.current || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(map.current)
    void document.fonts?.ready.then(measure)
    return () => ro.disconnect()
  }, [map, measure])
  return (
    <svg className="map-lines" aria-hidden="true">
      {lines.map(({ link, d }) => (
        <path key={`${link.kind} ${link.from} ${link.to}`} d={d} className={[quiet(link) && 'quiet', on.has(link) && 'on', stateOf(r, link.to).state === 'bad' && 'cut'].filter(Boolean).join(' ') || undefined} />
      ))}
    </svg>
  )
}

function List({ title, found, id, view, go }: { title: string; found: Map<string, MapLink>; id: string; view: View; go: (id: string) => void }) {
  if (!found.size) return null
  const { r, names } = view
  return (
    <div>
      <h3>{title}</h3>
      <ul>{[...found].map(([x, c]) => {
        const s = stateOf(r, x)
        return (
          <li key={x}><Led tone={s.state} label={s.text} /><span><button type="button" className="link" onClick={() => go(x)}>{names.get(x)}</button>{' '}
            <span className="muted">{c.from === id || c.to === id ? c.reason : `through ${names.get(c.from === x ? c.to : c.from)}`}</span></span></li>
        )
      })}</ul>
    </div>
  )
}

/** The lab as it is deployed: every machine and app, what depends on what, and how each part is right now. */
export default function LabMap() {
  const { limited, canWrite } = useRole()
  const going = useActiveRuns().filter((j) => !j.waiting)
  const { data, fresh, error } = useMap(going.map((j) => j.id).join(' '))
  const [attention, setAttention] = useState(false)
  const [extra, setExtra] = useState(false)
  const [chosen, setChosen] = useState<string | null>(null)
  const [unfolded, setUnfolded] = useState<ReadonlySet<string>>(new Set())
  const map = useRef<HTMLDivElement>(null), panel = useRef<HTMLElement>(null)
  const show = useRef<{ id: string; panel: boolean; scroll: boolean } | null>(null)

  const plan = useMemo(() => (data ? layout(data, attention) : null), [data, attention])
  const names = useMemo(() => new Map((data?.parts ?? []).map((p) => [p.id, p.kind === 'database' && p.machine ? `${p.name} on ${p.machine}` : p.name])), [data])
  const part = data?.parts.find((p) => p.id === chosen) ?? null  // it may be gone since
  const picked = part?.id ?? null
  const way = useMemo(() => {
    if (!data || !picked) return null
    const needs = needsOf(data.connections, picked), used = neededBy(data.connections, picked), backups = backupsOf(data.connections, picked)
    return { needs: needs.found, used: used.found, backups, on: new Set([...needs.links, ...used.links, ...backups.values()]), lit: new Set([picked, ...needs.found.keys(), ...used.found.keys(), ...backups.keys()]) }
  }, [data, picked])

  const close = useCallback(() => {
    const id = picked, inside = panel.current?.contains(document.activeElement)
    setChosen(null)
    if (!id || !inside) return
    // a part that is fine again is gone from "Needs attention": then the filter is next
    const back = map.current?.querySelector<HTMLElement>(`[data-id="${CSS.escape(id)}"]`) ?? map.current?.parentElement?.querySelector<HTMLElement>('.map-tools .active')
    back?.focus({ preventScroll: true })
  }, [picked])
  /** From the keyboard the panel is next: the part may be far from the end of the map. */
  const pick = (id: string, keyboard: boolean) => {
    if (id === picked) return close()
    show.current = { id, panel: keyboard, scroll: false }
    setChosen(id)
  }
  const go = (id: string) => {
    const at = data && layout(data).sheets.find((s) => s.idle.some((b) => b.machine.id === id))
    if (at) setUnfolded((old) => new Set(old).add(at.id))
    if (attention && !map.current?.querySelector(`[data-id="${CSS.escape(id)}"]`)) setAttention(false)
    show.current = { id, panel: true, scroll: true }
    setChosen(id)
  }
  useEffect(() => {
    const to = show.current
    if (!to || to.id !== picked) return
    show.current = null
    if (to.panel) panel.current?.focus({ preventScroll: true })
    const el = map.current?.querySelector(`[data-id="${CSS.escape(to.id)}"]`), behavior = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
    if (!el || !panel.current) return
    if (to.scroll) return el.scrollIntoView?.({ block: 'center', behavior })
    // what was selected must not end up under the panel
    const under = el.getBoundingClientRect().bottom + 12 - panel.current.getBoundingClientRect().top
    if (under > 0) window.scrollBy?.({ top: under, behavior })
  }, [picked, attention, unfolded])
  useEffect(() => {
    if (!picked) return
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('dialog[open], [aria-modal="true"]')) close() }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [picked, close])

  if (!data || !plan) return error ? <><header className="page-head"><h1>Map</h1><MapViews at="map" /></header><ErrorBox error={error} /></> : <PageSkeleton title="Map" />
  const count = (n: number, one: string, more: string) => <><strong>{n}</strong> {n === 1 ? one : more}</>
  const apps = data.parts.filter((p) => p.kind === 'app'), machines = data.parts.filter((p) => p.kind === 'machine')
  const silent = apps.filter((p) => stateOf(data, p.id).state === 'bad').length
  const empty = !machines.length && !apps.length
  const view: View = { r: data, names, picked, lit: way?.lit ?? null, fresh, pick }
  const cause = picked ? causeOf(data, picked) : null
  const state = picked ? stateOf(data, picked) : null
  const page = part && pageOf(part, data.parts)
  const column = (title: string, list: MapPart[]) => list.length > 0 && <><h2>{title}</h2>{list.map((p) => <Part key={p.id} p={p} view={view} outer />)}</>
  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row"><h1>Map</h1>
            {!empty && (
              <div className="page-facts" role="status">
                <span className="fact"><span>{count(apps.length, 'app', 'apps')}</span></span><span className="fact"><span>{count(machines.length, 'machine', 'machines')}</span></span>
                {silent > 0 && <span className="fact"><Led tone="bad" /><span>{count(silent, 'app has', 'apps have')} a problem</span></span>}
                {going.length > 0 && <a className="fact" href="#/runs"><Led tone="busy" /><span>{count(going.length, 'run', 'runs')} going</span></a>}
              </div>
            )}
          </div>
          <p>Select a part to see what it needs and what needs it.</p>
        </div>
        <MapViews at="map" />
      </header>
      <ErrorBox error={error && `The map could not be refreshed, it shows how it was at ${new Date(data.checked * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}: ${error}`} />
      {!data.proxmox.ok && !empty && <div className="error" role="alert"><Icon name="alert" /><span>Proxmox does not answer, so the state of the machines is not known{data.proxmox.error ? `: ${data.proxmox.error}` : ''}.</span></div>}
      {data.unread.map((u) => <div key={`${u.kind} ${u.id}`} className="error" role="alert"><Icon name="alert" /><span>{UNREAD[u.kind]} {u.name} is missing here, its file does not load: {u.error}</span></div>)}
      {empty && data.parts.length === 0 ? (
        <section className="card"><NoMachines limited={limited} canWrite={canWrite} /></section>
      ) : (
        <>
          <div className="map-tools">
            <div className="segmented" role="group" aria-label="What to show">
              <button type="button" className={attention ? '' : 'active'} aria-pressed={!attention} onClick={() => setAttention(false)}>Everything</button>
              <button type="button" className={attention ? 'active' : ''} aria-pressed={attention} onClick={() => setAttention(true)}>Needs attention</button>
            </div>
            {data.connections.some(quiet) && <label className="check lines-only"><input type="checkbox" checked={extra} onChange={(e) => setExtra(e.target.checked)} /> Show DNS and backup lines</label>}
          </div>
          {/* a click beside the parts lets go of the selection; the keyboard has Escape for it */}
          <div ref={map} className={`map${extra ? ' extra' : ''}${picked ? ' picked' : ''}${plan.access.length ? '' : ' no-access'}${plan.storage.length + plan.other.length ? '' : ' no-storage'}`}
            onClick={(e) => { if (picked && !(e.target as Element).closest('button, summary')) close() }}>
            {plan.access.length > 0 && <div className="map-col outer">{column('Access', plan.access)}</div>}
            <div className="map-col">
              {plan.sheets.map((s) => <NodeSheet key={s.id} s={s} view={view} open={unfolded.has(s.id)}
                toggle={(open) => setUnfolded((old) => { if (old.has(s.id) === open) return old; const next = new Set(old); if (open) next.add(s.id); else next.delete(s.id); return next })} />)}
              {plan.sheets.length === 0 && (
                <section className="card">{empty ? <NoMachines limited={limited} canWrite={canWrite} />
                  : data.proxmox.ok && !error ? <Empty title="Nothing needs attention">No machine and no app has a problem.</Empty> : <Empty title="No problem is known">{error ? 'The map could not be refreshed' : 'Proxmox does not answer'}, so this can be incomplete.</Empty>}</section>
              )}
            </div>
            {plan.storage.length + plan.other.length > 0 && <div className="map-col outer">{column('Storage and backup', plan.storage)}{column('Other services', plan.other)}</div>}
            <Lines map={map} r={data} on={way?.on ?? NOTHING} redraw={`${attention} ${[...unfolded].join(' ')}`} />
          </div>
          {part && way && state && (
            <section ref={panel} tabIndex={-1} className="map-info" aria-label={`Selected: ${part.name}`}>
              <div className="map-info-head"><Mark p={part} size={16} />
                <div><h2>{part.name}</h2><span className={`mrow-state ${state.state}`}><Led tone={state.state} /><span>{stateText(state, data.checked)}</span></span></div>
                {state.run && <a className="btn-link" href={`#/jobs/${state.run}`}>Open the run</a>}
                {page && <a className="btn-link" href={page[0]}>{page[1]}</a>}
                <button type="button" className="icon-btn" aria-label="Close" onClick={close}><Icon name="x" size={18} /></button>
              </div>
              {cause && <p>Look at {cause.kind === 'node' ? <strong>{cause.name}</strong> : <button type="button" className="link" onClick={() => go(cause.id)}><strong>{names.get(cause.id)}</strong></button>} first: {stateText(stateOf(data, cause.id), data.checked)}.</p>}
              {state.detail && <p className="muted small map-detail">{state.detail}</p>}
              <div className="parts">
                <List title="Needs" found={way.needs} id={part.id} view={view} go={go} />
                <List title="Needed by" found={way.used} id={part.id} view={view} go={go} />
                <List title={part.kind === 'service' ? 'Backs up' : 'Backed up on'} found={way.backups} id={part.id} view={view} go={go} />
                {way.lit.size === 1 && <p className="muted small">Proxer knows of nothing that is connected to it.</p>}
              </div>
            </section>
          )}
        </>
      )}
    </>
  )
}

const NOTHING: ReadonlySet<MapLink> = new Set()

const NoMachines = ({ limited, canWrite }: { limited: boolean; canWrite: boolean }) => limited
  ? <Empty title="No machines">No machine group gives you access to a machine yet.</Empty>
  : <Empty title="Nothing is deployed yet" action={canWrite && <a className="btn-link" href="#/vms/new">New machine</a>}>Machines and apps appear here by themselves.</Empty>
