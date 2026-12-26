import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './icons'

/** One entry: a link (`href`, `external`: to another application, in a new tab) or something to do (`onPick`). `note` says what it does, for entries where the label is not enough. */
export type MenuEntry = { label: string; icon: string; note?: string; disabled?: boolean } & ({ href: string; external?: boolean } | { onPick: () => void })

/**
 * The actions of one row behind a button with three dots. Arrow keys, Home and End move, Escape closes and gives the focus back,
 * Tab leaves the menu. Near the lower edge of the window it opens upwards.
 */
export default function RowMenu({ of, entries }: { of: string; entries: MenuEntry[] }) {
  const [open, setOpen] = useState(false)
  const [up, setUp] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const id = useId()
  const items = () => [...(list.current?.querySelectorAll<HTMLElement>('[role=menuitem]:not([aria-disabled=true])') ?? [])]

  useLayoutEffect(() => {
    if (!open || !list.current || !button.current) return
    const below = window.innerHeight - button.current.getBoundingClientRect().bottom
    const high = list.current.offsetHeight + 80  // the bottom bar of a phone covers the last part of the window
    setUp(below < high && button.current.getBoundingClientRect().top > high)
    items()[0]?.focus({ preventScroll: true })
  }, [open])
  useEffect(() => {
    if (!open) return
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', away)
    document.addEventListener('focusin', away)
    return () => { document.removeEventListener('pointerdown', away); document.removeEventListener('focusin', away) }
  }, [open])

  const close = () => { setOpen(false); button.current?.focus({ preventScroll: true }) }
  const onKey = (e: React.KeyboardEvent) => {
    if (!open) return
    const all = items(), at = all.indexOf(document.activeElement as HTMLElement)
    const to = e.key === 'ArrowDown' ? at + 1 : e.key === 'ArrowUp' ? at - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? all.length - 1 : null
    if (to !== null) { e.preventDefault(); all[(to + all.length) % all.length]?.focus() }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close() }
    else if (e.key === 'Tab') setOpen(false)
  }

  return (
    <div className="row-menu" ref={box} onKeyDown={onKey}>
      <button ref={button} type="button" className="icon-btn" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined}
        aria-label={`Actions for ${of}`} title="Actions" onClick={() => setOpen(!open)}><Icon name="more" /></button>
      {open && (
        <div ref={list} id={id} role="menu" aria-label={`Actions for ${of}`} className={`row-menu-list${up ? ' up' : ''}`}>
          {entries.map((e) => {
            const inner = <><Icon name={e.icon} /><span><span>{e.label}</span>{e.note && <span className="row-menu-note">{e.note}</span>}</span></>
            return 'href' in e
              ? <a key={e.label} role="menuitem" tabIndex={-1} href={e.href} {...(e.external ? { target: '_blank', rel: 'noreferrer' } : {})}>{inner}</a>
              // aria-disabled instead of disabled: the note says why, and it stays readable
              : <button key={e.label} type="button" role="menuitem" tabIndex={-1} aria-disabled={e.disabled || undefined}
                  onClick={() => { if (!e.disabled) { close(); e.onPick() } }}>{inner}</button>
          })}
        </div>
      )}
    </div>
  )
}
