import { useEffect, useRef, useState, type ReactNode } from 'react'
import { areaPath, isDetail, pageOf, type NavArea } from '../nav'
import { Icon } from './icons'
import { AREA_HUE } from './looks'
import { useGlide } from '../motion'
import { MOD } from '../shortcuts'

type Nav = { home: NavArea; areas: NavArea[]; settings: NavArea }

/** Proxer's own mark, the same as the icon of the browser tab. */
const Mark = () => (
  <svg className="brand-mark" viewBox="0 0 32 32" width="24" height="24" aria-hidden="true"><rect width="32" height="32" rx="8" /><path d="M11.5 24V8.5h5.6a4.9 4.9 0 0 1 0 9.8h-5.6" /></svg>
)

/** An area's link. On another page than the one it leads to it is marked too, but not as "this page". */
function AreaLink({ area, route, hotkey, size = 18 }: { area: NavArea; route: string[]; hotkey?: string; size?: number }) {
  const path = areaPath(area), here = area.pages.some((p) => p.path === pageOf(route))
  const exact = here && (route[0] ?? '') === path && route.length <= 1
  return (
    <a href={`#/${path}`} className={`nav-link c-${AREA_HUE[area.id]}${here ? ' active' : ''}`} aria-current={exact ? 'page' : here ? 'true' : undefined}
      title={hotkey ? `${area.label} (${hotkey})` : undefined} aria-keyshortcuts={hotkey}>
      <Icon name={area.icon} size={size} /><span>{area.label}</span>
    </a>
  )
}

/**
 * The side bar: search, the areas, and at its foot the state of the system, the settings and the account.
 * On a narrow screen it is the menu that "More" in the bottom bar opens.
 */
export function SideNav({ nav, route, onSearch, status, foot }: { nav: Nav; route: string[]; onSearch: () => void; status: ReactNode; foot: ReactNode }) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLElement>(null)
  const more = useRef<HTMLButtonElement>(null)
  // closes when the page changes, on Escape (the focus goes back to the button) and on a click outside
  const key = route.join('/')
  const [at, setAt] = useState(key)
  if (at !== key) { setAt(key); setOpen(false) }
  useEffect(() => {
    if (!open) return
    box.current?.querySelector<HTMLElement>('.nav-link')?.focus()
    const onDown = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node) && !more.current?.contains(e.target as Node)) setOpen(false) }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { setOpen(false); more.current?.focus() } }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])
  useGlide(box, pageOf(route), 'y', '.nav-link.active')
  const main = [nav.home, ...nav.areas]
  // the bottom bar: at most four areas and "More"
  const first = ['overview', 'apps', 'machines', 'activity']
  const short = main.filter((a) => first.includes(a.id))
  const current = [...main, nav.settings].find((a) => a.pages.some((p) => p.path === pageOf(route)))
  const inMore = !!current && !short.includes(current)
  return (
    <>
      <header className="phone-bar">
        <a href="#/" className="brand" aria-label="Proxer, to the overview"><Mark />Proxer</a>
        <div className="phone-tools">{status}
          <button className="icon-btn" onClick={onSearch} aria-label="Search and jump"><Icon name="search" size={18} /></button>
        </div>
      </header>
      <aside ref={box} className={open ? 'side open' : 'side'} id="side" aria-label="Proxer">
        <a href="#/" className="brand" aria-label="Proxer, to the overview"><Mark />Proxer</a>
        <button className="search-btn" onClick={() => { setOpen(false); onSearch() }} aria-label={`Search and jump (${MOD} K)`}>
          <Icon name="search" size={17} /><span className="grow">Search</span><kbd>{MOD} K</kbd>
        </button>
        <nav className="side-areas" aria-label="Main">
          {main.map((a, i) => <AreaLink key={a.id} area={a} route={route} hotkey={i ? String(i) : 'D'} />)}
        </nav>
        <div className="side-foot">
          <div className="side-status">{status}</div>
          <AreaLink area={nav.settings} route={route} hotkey="," />
          {foot}
        </div>
      </aside>
      <nav className="bottom-bar" aria-label="Main, short">
        {short.map((a) => <AreaLink key={a.id} area={a} route={route} size={20} />)}
        <button ref={more} className={open || inMore ? 'nav-link active' : 'nav-link'} aria-expanded={open} aria-controls="side" onClick={() => setOpen((o) => !o)}>
          <Icon name="more" size={20} /><span>More</span>
        </button>
      </nav>
    </>
  )
}

/** The pages of the open area as tabs. Nothing for an area with one page, and on a page about one single thing. */
export function AreaTabs({ nav, route }: { nav: Nav; route: string[] }) {
  const here = pageOf(route)
  const area = [nav.home, ...nav.areas, nav.settings].find((a) => a.pages.some((p) => p.path === here))
  if (!area || area.pages.length < 2 || isDetail(route)) return null
  return <TabRow key={area.id} area={area} here={here} />
}

function TabRow({ area, here }: { area: NavArea; here: string }) {
  const box = useRef<HTMLElement>(null)
  // on a phone the tabs may be wider than the screen: the open one is in sight
  useEffect(() => {
    const nav = box.current, tab = nav?.querySelector<HTMLElement>('.tab.active')
    if (nav && tab) nav.scrollLeft = Math.max(0, tab.offsetLeft - nav.offsetLeft + tab.offsetWidth - nav.clientWidth)
  }, [here])
  useGlide(box, here, 'x')
  return (
    <nav ref={box} className={`tabs glide area-tabs c-${AREA_HUE[area.id]}`} aria-label={area.label}>
      {area.pages.map((p) => (
        <a key={p.path} href={`#/${p.path}`} className={p.path === here ? 'tab active' : 'tab'} aria-current={p.path === here ? 'page' : undefined}><Icon name={p.icon} size={15} />{p.label}</a>
      ))}
    </nav>
  )
}
