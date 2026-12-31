/** The board of the dashboard as it is looked at: tiles, widgets and headings where src/board.ts puts them. */
import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { api } from '../api'
import { appHref } from '../apps'
import { COLUMNS, columnsFor, faceOf, GAP, isHeading, HEADING, narrow, places, reading, ROW, rows, type Face } from '../board'
import { stateText } from '../labmap'
import { ago } from '../pages/jobUtils'
import { runTitle } from '../runWords'
import { shortUrl, THEMES, WIDGETS, type Draft } from '../serviceDashboard'
import { useMode } from '../theme'
import type { DashboardReport, DashboardTile, DashboardWidget, Place, TileLogo, WidgetData, WidgetItem } from '../types'
import { categoryLook, Icon } from './icons'
import { connectionLook, type Look } from './looks'
import { Led } from './ui'

/** The key of the lasting link when the board is drawn for it: whoever looks has no login, so nothing leads into Proxer. */
export const SharedKey = createContext<string | null>(null)
/** The ground the logos are seen on. */
const Ground = createContext<'light' | 'dark'>('light')

// --- the room a theme is drawn in ---------------------------------------------------------------------------
/** Everything inside has the looks of the theme (src/dashboard.css). */
export function Canvas({ theme, accent, className, children }: { theme: Draft['theme']; accent: string; className?: string; children: ReactNode }) {
  const mode = useMode(), ground = THEMES.find((t) => t.id === theme)?.ground ?? mode
  return (
    <Ground.Provider value={ground}>
      <div className={`sd-canvas${accent ? ` accent c-${accent}` : ''}${className ? ` ${className}` : ''}`} data-look={theme} data-ground={ground}>{children}</div>
    </Ground.Provider>
  )
}

// --- logos --------------------------------------------------------------------------------------------------
const pictures = new Map<string, Promise<string>>()  // of the lasting link: name -> the picture itself
function useLogo(name: string): string | null {
  const key = useContext(SharedKey)
  const [got, setGot] = useState<{ name: string; src: string } | null>(null)
  useEffect(() => {
    if (key === null) return
    let stop = false
    if (!pictures.has(name)) pictures.set(name, api.sharedLogo(key, name))
    pictures.get(name)!.then((src) => { if (!stop) setGot({ name, src }) }, () => { pictures.delete(name) })
    return () => { stop = true }
  }, [key, name])
  return key === null ? `/api/dashboard/logos/${encodeURIComponent(name)}` : got?.name === name ? got.src : null
}
function Logo({ logo, fallback }: { logo: TileLogo; fallback: ReactNode }) {
  const ground = useContext(Ground), src = useLogo(logo[ground])
  const [broken, setBroken] = useState<string | null>(null)
  if (!src || broken === src) return fallback
  return <span className={`sd-logo${logo.plate.includes(ground) ? ' plate' : ''}`} aria-hidden="true"><img src={src} alt="" draggable={false} onError={() => setBroken(src)} /></span>
}

const LOOK: Record<DashboardTile['kind'], Look> = { app: ['grid', 'gray'], service: ['plug', 'gray'], deployed: ['box', 'blue'], host: ['globe', 'purple'], proxmox: ['server', 'coral'], link: ['link', 'blue'] }
/** Icon and hue of a tile, by what it is, unless somebody picked others. */
export function tileLook(t: DashboardTile): Look {
  const [icon, hue] = t.kind === 'app' ? categoryLook(t.category ?? '', t.set_icon) : t.kind === 'service' ? connectionLook(t.capabilities ?? []) : LOOK[t.kind]
  return [t.icon && !t.icon.startsWith('logo:') ? t.icon : icon, t.color || t.logo?.hue || hue]
}
export function Mark({ t }: { t: DashboardTile }) {
  const icon = <span className="sd-logo drawn" aria-hidden="true"><Icon name={tileLook(t)[0]} size={24} /></span>
  return t.logo ? <Logo logo={t.logo} fallback={icon} /> : icon
}

// --- a tile -------------------------------------------------------------------------------------------------
/** Where Proxer itself has the thing; for a tile without an address. */
const inProxer = (t: DashboardTile) => {
  const id = t.id.slice(t.id.indexOf(':') + 1)
  return t.kind === 'app' ? appHref(id) : t.kind === 'service' ? `#/integrations/${encodeURIComponent(id)}` : t.kind === 'deployed' ? `#/integrations/${encodeURIComponent(id.split(':')[0])}` : null
}

export function TileFace({ t, checked, face }: { t: DashboardTile; checked: number; face: Face }) {
  const s = t.state, said = s && stateText(s, checked), calm = !s || s.state === 'ok' || s.state === 'off' || s.state === 'none'
  const sub = [t.version, t.description || (t.url ? shortUrl(t.url).split('/')[0] : 'no web address')].filter(Boolean).join(' · ')
  // what is fine says so with its lamp alone, unless there is room: the word is for what is not
  const word = s && (!calm || face === 'big') && face !== 'icon' && face !== 'line'
  return (
    <>
      <Mark t={t} />
      <span className="sd-text">
        <strong>{t.name}</strong>
        {(!word || face === 'big') && face !== 'line' && face !== 'icon' && <span className="sd-sub">{sub}</span>}
        {s && <span className={word ? `sd-state ${s.state}` : 'sr-only'}>{said}</span>}
      </span>
      {s && <span className="sd-lamp" title={s.detail ? `${said}: ${s.detail}` : said ?? undefined}><Led tone={s.state} /></span>}
    </>
  )
}
function Tile({ t, checked, face }: { t: DashboardTile; checked: number; face: Face }) {
  const own = useContext(SharedKey) === null ? inProxer(t) : null, href = t.url || own
  const looks = { className: `sd-tile c-${tileLook(t)[1]} face-${face}`, 'data-state': t.state?.state, title: face === 'icon' ? t.name : t.url || undefined }
  const inside = <TileFace t={t} checked={checked} face={face} />
  return href ? <a {...looks} href={href} target="_blank" rel="noreferrer">{inside}</a> : <div {...looks}>{inside}</div>
}

// --- a widget -----------------------------------------------------------------------------------------------
function useTime() {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => { const t = window.setInterval(() => setNow(new Date()), 1000); return () => window.clearInterval(t) }, [])
  return now
}
export function Clock({ size }: { size?: { width: number; height: number } }) {
  const now = useTime()
  const lines = !size || size.height >= 70
  const time = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const px = size && Math.min(size.width / (time.length * .62), size.height * (lines ? .52 : .8), 160)
  return (
    <div className="sd-clock" style={px ? { fontSize: px } : undefined}>
      <time>{time}</time>
      {lines && <span>{now.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' })}</span>}
    </div>
  )
}

const itemText = (i: WidgetItem) => (i.run ? runTitle(i.run) : i.text ?? '')
const itemEnd = (i: WidgetItem) => i.percent != null ? `${Math.round(i.percent)}%` : i.count != null ? String(i.count) : i.days != null ? `${i.days} d` : i.at ? ago(i.at) : ''
function Item({ i }: { i: WidgetItem }) {
  const inside = <><Led tone={i.state} /><span className="sd-item-text">{itemText(i)}{i.sub && <span className="sd-sub"> {i.sub}</span>}</span><span className="sd-item-end">{itemEnd(i)}</span></>
  return <li>{i.href ? <a href={i.href}>{inside}</a> : <span>{inside}</span>}</li>
}

/** 24 hours of service checks, one bar for each step. */
function Hours({ steps }: { steps: [number, number, number, number][] }) {
  const last = steps.slice(-48)
  return <span className="sd-hours" role="img" aria-label={`Service checks: ${last.filter((s) => s[2]).length} of the last ${last.length} steps with a failure`}>{last.map(([t, ok, bad]) => <i key={t} className={bad ? 'bad' : ok ? 'ok' : ''} />)}</span>
}

const ITEM = 30, HEAD = 28, FIGURE = 44, WORDS = 30, PAD = 28
/** What a widget says, as much of it as fits into `height` (pixels of a laptop). */
export function WidgetFace({ w, d, height, width }: { w: DashboardWidget; d?: WidgetData; height: number; width: number }) {
  const { name, icon } = WIDGETS[w.kind], title = w.title || name
  if (w.kind === 'clock') return <Clock size={{ width: width - PAD, height: height - 16 }} />
  if (w.kind === 'note') return <><strong className="sd-w-title">{w.title}</strong><p className="sd-note">{w.text || 'An empty note'}</p></>
  if (!d) return <><span className="sd-w-head"><Icon name={icon} size={16} /><strong className="sd-w-title">{title}</strong></span><span className="sd-sub">not known</span></>
  const low = height < 60, extra = d.bars?.length ? d.bars.length * 21 : d.history?.length ? 40 : 0
  const bars = !!d.bars?.length && height >= PAD + HEAD + 21 + extra
  const figure = d.value !== undefined ? <span className="sd-value">{d.value}{d.of !== undefined && <small> / {d.of}</small>}{d.unit && <small> {d.unit}</small>}</span> : null
  let left = height - PAD - HEAD - (figure ? FIGURE : WORDS)
  const hours = !!d.history?.length && left >= extra
  left -= bars || hours ? extra : 0
  const list = (d.items ?? []).slice(0, Math.max(0, Math.floor(left / ITEM)))
  // behind the lasting link there is no list: then the number takes its room
  const large = !list.length && !bars && !hours && height >= 140
  if (low) return <><Icon name={icon} size={16} /><strong className="sd-w-title">{title}</strong><span className="sd-w-low">{figure}{!figure && <span className="sd-sub">{d.label}</span>}</span><Led tone={d.state} label={d.label} /></>
  return (
    <>
      <span className="sd-w-head"><Icon name={icon} size={16} /><strong className="sd-w-title">{title}</strong><Led tone={d.state} label={d.text ?? d.label} /></span>
      <span className={`sd-figure${figure ? large ? ' large' : '' : ' words'}`}>{figure}<span className="sd-label">{figure ? d.label : d.label.charAt(0).toUpperCase() + d.label.slice(1)}{!figure && d.checked ? <span className="sd-sub"> {ago(d.checked)}</span> : null}</span></span>
      {bars ? <span className="sd-bars">{d.bars!.map((b) => <span key={b.label}><span>{b.label}</span><span className="sd-bar"><i style={{ transform: `scaleX(${b.percent / 100})` }} className={b.percent >= 85 && b.label !== 'CPU' ? 'warn' : ''} /></span><b>{b.percent}%</b></span>)}</span>
        : d.bars?.length ? <span className="sd-sub">{d.bars.map((b) => `${b.label} ${b.percent}%`).join(', ')}</span> : null}
      {hours && <Hours steps={d.history!} />}
      {list.length > 0 && <ul className="sd-items">{list.map((i, n) => <Item key={n} i={i} />)}</ul>}
    </>
  )
}
function Widget({ w, d, height, width }: { w: DashboardWidget; d?: WidgetData; height: number; width: number }) {
  const [, hue] = [WIDGETS[w.kind].icon, WIDGETS[w.kind].hue]
  const inside = <WidgetFace w={w} d={d} height={height} width={width} />
  const looks = { className: `sd-tile sd-widget c-${hue}${height < 60 ? ' low' : ''}`, 'data-state': d?.state, 'data-kind': w.kind }
  // the entries of a list are links themselves, so then only the title could be one: the page of all of them is one of these links away
  return d?.href && !(d.items?.length && height > 150) ? <a {...looks} href={d.href}>{inside}</a> : <div {...looks}>{inside}</div>
}

// --- the board ----------------------------------------------------------------------------------------------
/** The width of an element, followed while it changes. */
export function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(1200)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const look = () => { if (el.clientWidth) setWidth(el.clientWidth) }
    look()
    if (typeof ResizeObserver === 'undefined') return
    const seen = new ResizeObserver(look)
    seen.observe(el)
    return () => seen.disconnect()
  }, [])
  return [ref, width]
}

export const cellOf = (width: number, columns: number, u: number) => (width + GAP * u) / columns
export const spot = (p: Place): CSSProperties => ({ '--x': p.x, '--y': p.y, '--w': p.w, '--h': p.h }) as CSSProperties
/** Height of a thing of `h` rows, in pixels of a laptop. */
export const highOf = (h: number) => h * (ROW + GAP) - GAP

/** One thing of the board, drawn for the place it has. `width` in pixels of a laptop. */
export function Thing({ p, d, data, checked, width }: { p: Place; d: Draft; data: DashboardReport['data']; checked: number; width: number }) {
  if (isHeading(p.id)) return <h2 className="sd-group">{p.id.slice(HEADING.length)}</h2>
  const w = d.widgets.find((x) => x.id === p.id)
  if (w) return <Widget w={w} d={data[w.kind]} height={highOf(p.h)} width={width} />
  const t = d.tiles.find((x) => x.id === p.id)
  return t ? <Tile t={t} checked={checked} face={faceOf(width, p.h)} /> : null
}

/** `room`: how much height there is on a screen that nobody scrolls; then everything grows as far as it fits. */
export function Board({ d, data, checked, room }: { d: Draft; data: DashboardReport['data']; checked: number; room?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>()
  const columns = columnsFor(width), list = reading(narrow(places(d), columns)), high = rows(list) * (ROW + GAP) - GAP
  const u = room === undefined || columns < COLUMNS ? 1 : Math.max(1, Math.min(3, width / 1240, room / Math.max(high, 1)))
  return (
    <div ref={ref} className="sd-board" style={{ '--cols': columns, '--rows': rows(list), '--u': u } as CSSProperties}>
      {list.map((p) => <div key={p.id} className="sd-at" style={spot(p)}><Thing p={p} d={d} data={data} checked={checked} width={(p.w * cellOf(width, columns, u)) / u - GAP} /></div>)}
    </div>
  )
}
