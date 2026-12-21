import { useLayoutEffect, useRef, type ReactNode } from 'react'

/**
 * Tabs whose active pill slides over from the tab that was active before. The tab and its content switch at once;
 * only the pill (`.tabs.glide .tab.active::before`) moves, as a CSS animation, so `prefers-reduced-motion` turns it
 * off like every other one. Between tabs on different lines there is no slide.
 */
export default function GlideTabs<T extends string>({ tabs, active, onSelect }: { tabs: { id: T; label: ReactNode }[]; active: T; onSelect: (id: T) => void }) {
  const list = useRef<HTMLDivElement>(null)
  const from = useRef<{ left: number; top: number; width: number } | null>(null)
  const current = () => list.current?.querySelector<HTMLElement>('.tab.active')
  const select = (id: T) => {
    const el = current()
    // measured before the switch: the active label is bolder, so the tabs shift a little with it
    from.current = el && id !== active ? { left: el.offsetLeft, top: el.offsetTop, width: el.offsetWidth } : null
    onSelect(id)
  }
  useLayoutEffect(() => {
    const el = current()
    const old = from.current
    from.current = null
    if (!el || !old || old.top !== el.offsetTop) return
    el.style.setProperty('--glide-x', `${old.left - el.offsetLeft}px`)
    el.style.setProperty('--glide-w', `${old.width}px`)
    el.classList.add('gliding')
    return () => el.classList.remove('gliding')
  }, [active])
  return (
    <div ref={list} className="tabs glide" role="tablist">
      {tabs.map(({ id, label }) => (
        <button key={id} role="tab" aria-selected={active === id} className={active === id ? 'tab active' : 'tab'} onClick={() => select(id)}>{label}</button>
      ))}
    </div>
  )
}
