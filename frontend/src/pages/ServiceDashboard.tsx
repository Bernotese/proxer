import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import '@fontsource/barlow-condensed/500.css'
import '@fontsource/barlow-condensed/600.css'
import '@fontsource-variable/nunito'
import '../dashboard.css'
import { onWrite, seen } from '../answers'
import { api, ApiError } from '../api'
import { Icon } from '../components/icons'
import { Board, Canvas, Clock, SharedKey, TileFace, tileLook } from '../components/Board'
import { ask } from '../components/Confirm'
import DocsLink from '../components/DocsLink'
import { Empty, ErrorBox, Field, Led, Modal, PageSkeleton } from '../components/ui'
import { copyText } from '../copy'
import { useRole } from '../me'
import { reloadApp } from '../router'
import { draftOf, find, KIOSK, reportOf, sharedUrl, summary, THEMES, type Draft } from '../serviceDashboard'
import { useTheme } from '../theme'
import type { DashboardLink, DashboardReport, DashboardTile } from '../types'
import DashboardEditor from './DashboardEditor'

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

/** What fits the words somebody types, without the arrangement. */
function Results({ d, q, checked }: { d: Draft; q: string; checked: number }) {
  const hits = find(d, q)
  if (!hits.length) return <p className="muted" role="status">Nothing here is called “{q}”.</p>
  return (
    <div className="sd-results">{hits.map((t) => {
      const looks = { className: `sd-tile face-row c-${tileLook(t)[1]}`, 'data-state': t.state?.state }
      return t.url ? <a key={t.id} {...looks} href={t.url} target="_blank" rel="noreferrer"><TileFace t={t} checked={checked} face="row" /></a>
        : <div key={t.id} {...looks}><TileFace t={t} checked={checked} face="row" /></div>
    })}</div>
  )
}

/** The field that filters while one types; Enter opens the first tile. */
function Find({ q, setQ, d }: { q: string; setQ: (q: string) => void; d: Draft }) {
  const open = (e: FormEvent) => {
    e.preventDefault()
    const first = q && find(d, q).find((t) => t.url)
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
  const [editing, setEditing] = useState<DashboardReport | null>(null)
  const [busy, setBusy] = useState(false)
  const [refused, setRefused] = useState<string | null>(null)
  const shown = useMemo(() => data && draftOf(data), [data])
  if (!data || !shown) return error ? <ErrorBox error={error} /> : <PageSkeleton title="Dashboard" />
  if (editing) return <DashboardEditor data={editing} onClose={(r) => { if (r) setData(r); setEditing(null) }} />
  // asked again, with what the widgets say that are not there yet
  const edit = () => {
    setBusy(true); setRefused(null)
    api.dashboardToEdit().then(setEditing, (e) => setRefused((e as Error).message)).finally(() => setBusy(false))
  }
  const empty = !shown.widgets.length && !shown.tiles.some((t) => !t.hidden)
  return (
    <>
      <div className="page-head">
        <div>
          <div className="title-row"><h1>{data.title || 'Dashboard'}</h1><Facts tiles={data.tiles} /></div>
          <p>Your services, one click away. <DocsLink to="dashboard" /></p>
        </div>
        <div className="row gap wrap">
          {!empty && <Find q={q} setQ={setQ} d={shown} />}
          {admin && <button onClick={() => setLinking(true)}><Icon name="link" />Lasting link</button>}
          <a className="btn-link" href={KIOSK} target="_blank" rel="noreferrer"><Icon name="external" />Open in a new tab</a>
          {/* limited accounts get no config: they cannot save it either */}
          {canWrite && data.config && <button onClick={edit} disabled={busy}><Icon name="edit" />Edit</button>}
        </div>
      </div>
      <ErrorBox error={error ?? refused ?? data.error} />
      {empty ? <Empty title="Nothing to open yet">Apps with a web address, external services and proxy hosts show up here by themselves.</Empty>
        : <Canvas theme={shown.theme} accent={shown.accent}>{q ? <Results d={shown} q={q} checked={data.checked} /> : <Board d={shown} data={data.data} checked={data.checked} />}</Canvas>}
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
        <p>An address that always shows this dashboard, without a login and without an end. It opens nothing else of Proxer, but whoever has it sees the names, addresses and states of your services, your notes, and the numbers of the widgets about Proxer (how many runs failed, not which). In the editor each of them can be kept from it.</p>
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

// --- kiosk --------------------------------------------------------------------------------------------------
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
  return <SharedKey.Provider value={link}><Screen data={data} error={error} shared /></SharedKey.Provider>
}

/** How much height the board has below what stands above it. */
function useRoom(): [(el: HTMLElement | null) => void, number] {
  const [top, setTop] = useState<HTMLElement | null>(null)
  const [room, setRoom] = useState(0)
  useEffect(() => {
    if (!top) return
    const look = () => setRoom(window.innerHeight - top.getBoundingClientRect().bottom - window.scrollY - 40)
    look()
    window.addEventListener('resize', look)
    const seen = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(look)
    seen?.observe(top)
    return () => { window.removeEventListener('resize', look); seen?.disconnect() }
  }, [top])
  return [setTop, room]
}

function Screen({ data, error, shared }: { data: DashboardReport | null; error: string | null; shared?: boolean }) {
  const [q, setQ] = useState('')
  const [theme, toggle] = useTheme()
  const [full, setFull] = useState(false)
  const [top, room] = useRoom()
  useEffect(() => {
    const on = () => setFull(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', on)
    return () => document.removeEventListener('fullscreenchange', on)
  }, [])
  const title = data?.title || 'Dashboard'
  useEffect(() => { const old = document.title; document.title = title; return () => { document.title = old } }, [title])
  if (!data) return <div className="sd-alone">{error ? <ErrorBox error={error} /> : <PageSkeleton title="Dashboard" />}</div>
  const d = draftOf(data)
  const label = theme === 'dark' ? 'Switch to light' : 'Switch to dark', fullLabel = full ? 'Leave full screen' : 'Full screen'
  return (
    <Canvas theme={d.theme} accent={d.accent} className="alone">
      <header className="sd-top" ref={top}>
        <div><h1>{title}</h1><Facts tiles={data.tiles} /></div>
        <div className="sd-tools">
          <Find q={q} setQ={setQ} d={d} />
          {!THEMES.find((t) => t.id === d.theme)?.ground && <button className="icon-btn" onClick={toggle} title={label} aria-label={label}><Icon name={theme === 'dark' ? 'sun' : 'moon'} size={18} /></button>}
          {document.fullscreenEnabled && <button className="icon-btn" title={fullLabel} aria-label={fullLabel}
            onClick={() => { void (full ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {}) }}><Icon name="screen" size={18} /></button>}
          {!shared && <a className="icon-btn" href="#/dashboard" title="Open Proxer" aria-label="Open Proxer"><Icon name="settings" size={18} /></a>}
        </div>
        {!d.widgets.some((w) => w.kind === 'clock') && <Clock />}
        {error && <p className="warn-text sd-old" role="status">Proxer does not answer. What you see is from {new Date(data.checked * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.</p>}
      </header>
      {q ? <Results d={d} q={q} checked={data.checked} /> : <Board d={d} data={data.data} checked={data.checked} room={room} />}
    </Canvas>
  )
}
