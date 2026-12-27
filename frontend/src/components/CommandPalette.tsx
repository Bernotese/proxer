import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { askHub } from '../hub'
import { useRole } from '../me'
import { go } from '../router'
import { Icon } from './icons'
import { useDialogFocus } from './ui'

/** An entry of the search. `also` is further text it is found by (an ID that the label does not show). */
export type PaletteItem = { label: string; hint: string; icon: string; path: string; also?: string }

/** The search entry of an image: it opens that image on the Images page and is found by name and by ID. */
const imageItem = (img: { id: string; name?: string | null }): PaletteItem => ({
  label: img.name || img.id, hint: img.name && img.name !== img.id ? `Image · ${img.id}` : 'Image', icon: 'image',
  path: `/images/${encodeURIComponent(img.id)}`, also: img.id,
})

/**
 * Ctrl/Cmd+K quick jump: pages and what is inside them, apps, machines, hosts, images, modules, jobs, connections and secrets. Mount it only while open; it loads its lists then.
 * A dialog like <Modal>: Tab stays in the search field, Escape closes it and the focus goes back to where it was.
 */
export default function CommandPalette({ pages, onClose }: { pages: PaletteItem[]; onClose: () => void }) {
  const { limited } = useRole()
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const [extra, setExtra] = useState<PaletteItem[]>([])
  const box = useRef<HTMLDivElement>(null)
  useDialogFocus(box, onClose)

  useEffect(() => {
    Promise.allSettled([api.vms(), api.hosts(), api.images(), api.modules(), api.apps(), api.jobDefs(), api.integrations(), api.secrets()]).then(([v, h, i, m, a, j, c, s]) => {
      const items: PaletteItem[] = []
      if (a.status === 'fulfilled') a.value.apps.forEach((x) => items.push({ label: x.name, hint: 'App', icon: 'grid', path: `/apps/${x.app.id}`, also: `${x.app.id} ${x.app.address.name}` }))
      if (v.status === 'fulfilled') v.value.forEach(({ vm }) => items.push({ label: vm.name, hint: 'Machine', icon: 'server', path: `/vms/${vm.name}` }))
      if (h.status === 'fulfilled') h.value.hosts.forEach(({ host }) => items.push({ label: host.name, hint: 'Host', icon: 'host', path: `/hosts/${host.name}` }))
      if (i.status === 'fulfilled') i.value.images.forEach((img) => items.push(imageItem(img)))
      if (m.status === 'fulfilled') m.value.forEach((mod) => items.push({ label: mod.name, hint: 'Module', icon: 'modules', path: `/modules/${mod.id}` }))
      if (j.status === 'fulfilled') j.value.jobs.forEach(({ job }) => items.push({ label: job.name || job.id, hint: 'Job', icon: 'jobs', path: `/jobs/def/${encodeURIComponent(job.id)}`, also: `${job.id} ${job.description ?? ''}` }))
      if (c.status === 'fulfilled') c.value.integrations.forEach((x) => items.push({ label: x.name || x.id, hint: `Connection · ${x.label}`, icon: 'plug', path: `/integrations/${encodeURIComponent(x.id)}`, also: x.id }))
      if (s.status === 'fulfilled') s.value.forEach((x) => items.push({ label: x.name, hint: 'Secret', icon: 'key', path: `/secrets/${x.name}`, also: x.description }))
      setExtra(items)
    })
  }, [])

  const results = useMemo(() => {
    const all = [...pages, ...extra]
    const s = q.trim().toLowerCase()
    if (!s) return all.slice(0, 40)
    // every word has to be somewhere in the entry; a hit in the label comes before one in the other words
    const words = s.split(/\s+/)
    const hits = all.filter((it) => { const text = `${it.label} ${it.hint} ${it.also ?? ''}`.toLowerCase(); return words.every((w) => text.includes(w)) })
    const inLabel = (it: PaletteItem) => (it.label.toLowerCase().includes(s) ? 0 : 1)
    return hits.sort((x, y) => inLabel(x) - inLabel(y)).slice(0, 40)
  }, [q, pages, extra])

  const pick = (it?: PaletteItem) => { if (it) { go(it.path); onClose() } }
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setSel((n) => Math.min(results.length - 1, n + 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setSel((n) => Math.max(0, n - 1)) }
    else if (e.key === 'Enter') { e.preventDefault(); pick(results[sel]) }
  }

  return (
    <div className="modal-backdrop palette-backdrop" onClick={onClose}>
      <div ref={box} className="cmdk" role="dialog" aria-modal="true" aria-label="Go to" onClick={(e) => e.stopPropagation()}>
        <div className="cmdk-input">
          <Icon name="search" />
          <input value={q} placeholder="Go to a page, setting, app, machine, job, module…" aria-label="Search"
            role="combobox" aria-expanded="true" aria-controls="cmdk-list" aria-activedescendant={results[sel] ? `cmdk-${sel}` : undefined}
            onChange={(e) => { setQ(e.target.value); setSel(0) }} onKeyDown={onKey} />
          <kbd>Esc</kbd>
        </div>
        <ul className="cmdk-list" id="cmdk-list" role="listbox">
          {results.length === 0 && <li className="cmdk-empty muted">Nothing here matches “{q}”.{!limited && <> <button type="button" className="link" onClick={() => { askHub(q.trim()); go('/modules/~hub'); onClose() }}>Search the hub for it</button></>}</li>}
          {results.map((it, i) => (
            <li key={`${it.hint}-${it.path}-${it.label}`} id={`cmdk-${i}`} role="option" aria-selected={i === sel}
              className={i === sel ? 'active' : ''} onMouseEnter={() => setSel(i)} onClick={() => pick(it)}>
              <Icon name={it.icon} /><span className="grow ellipsis">{it.label}</span><span className="muted small">{it.hint}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
