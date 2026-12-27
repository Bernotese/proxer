import type { ReactNode } from 'react'

type Shown = [id: string, label: string, count: number]

/** The one row above a catalog of modules: search, what to show, the category. Each choice says how many there are. */
export function CatalogFilter({ query, onQuery, placeholder, label, show, onShow, options, category, onCategory, categories, children }: {
  query: string; onQuery: (q: string) => void; placeholder: string; label: string
  show: string; onShow: (s: string) => void; options: Shown[]
  category: string; onCategory: (c: string) => void; categories: string[]; children?: ReactNode
}) {
  // the list below is grouped by category, so the choice needs no numbers of its own
  return (
    <div className="toolbar catalog-filter">
      <input className="search" type="search" aria-label={label} placeholder={placeholder} value={query} onChange={(e) => onQuery(e.target.value)} />
      <select aria-label="Show" value={show} onChange={(e) => onShow(e.target.value)}>
        {options.filter(([id, , n], i) => i === 0 || n > 0 || id === show).map(([id, text, n]) => <option key={id} value={id}>{text} ({n})</option>)}
      </select>
      <select aria-label="Category" value={category} onChange={(e) => onCategory(e.target.value)}>
        <option value="">Every category</option>
        {categories.map((c) => <option key={c} value={c}>{c}</option>)}
      </select>
      {children}
    </div>
  )
}
