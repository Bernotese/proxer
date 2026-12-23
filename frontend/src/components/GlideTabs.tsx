import { useRef, type ReactNode } from 'react'
import { useGlide } from '../motion'

/** Tabs whose underline slides over from the tab that was active before. */
export default function GlideTabs<T extends string>({ tabs, active, onSelect }: { tabs: { id: T; label: ReactNode }[]; active: T; onSelect: (id: T) => void }) {
  const list = useRef<HTMLDivElement>(null)
  useGlide(list, active, 'x')
  return (
    <div ref={list} className="tabs glide" role="tablist">
      {tabs.map(({ id, label }) => (
        <button key={id} role="tab" aria-selected={active === id} className={active === id ? 'tab active' : 'tab'} onClick={() => onSelect(id)}>{label}</button>
      ))}
    </div>
  )
}
