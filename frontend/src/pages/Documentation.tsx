import { useEffect, useMemo, useRef, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import NotesFolder from '../components/NotesFolder'
import { Icon } from '../components/icons'
import { Markdown } from '../components/Markdown'
import { Card, ErrorBox, PageSkeleton } from '../components/ui'
import type { DocHeld, DocPage, Documentation as Answer } from '../types'

const LIST = '/api/documentation?text=true'
/** Where a page of Proxer shows the same thing, to change what is on the page. */
const SOURCE: Record<string, (id: string) => string> = {
  machine: (id) => `#/vms/${id}`, host: (id) => `#/hosts/${id}`, app: (id) => `#/apps/${id}`, service: (id) => `#/integrations/${id}`, network: (id) => `#/subnets/${id}`, job: (id) => `#/jobs/def/${id}`,
}
const short = (path: string, folder: string) => path.slice(folder.length + 1).replace(/\.md$/, '')
/** The address of a page: its path without the top folder and the ending. */
const hrefOf = (path: string, folder: string) => `#/documentation/${short(path, folder).split('/').map(encodeURIComponent).join('/')}`

function Held({ held }: { held: DocHeld[] }) {
  return (
    <div className="error doc-held" role="alert"><Icon name="alert" />
      <div><strong>{held.length === 1 ? 'One page is held back' : `${held.length} pages are held back`}</strong>
        <ul>{held.map((h, i) => (
          <li key={i}>{h.id && SOURCE[h.kind] ? <a href={SOURCE[h.kind](h.id)}>{h.path}</a> : <span>{h.path}</span>}: {
            !h.leak ? 'it could not be made. The system log says more.'
              : h.secrets.length ? <>a text on it holds the value of the secret {h.secrets.map((s, n) => <span key={s}>{n > 0 && ', '}<code>{s}</code></span>)}. Take it out there.</>
                : 'a text on it holds a value of the secret store. Take it out there.'}</li>
        ))}</ul></div>
    </div>
  )
}

/** The homelab as notes for Obsidian: every page as it will be, and all of them as a ZIP. */
export default function Documentation({ at }: { at: string }) {
  const [data, setData] = useState(() => seen<Answer>(LIST))
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)  // the tree on a narrow screen, where it is above the page
  const page = useRef<HTMLDivElement>(null)
  const before = useRef(at)
  useEffect(() => { api.documentation().then(setData).catch((e) => setError((e as Error).message)) }, [])
  useEffect(() => {  // another page starts at its top, and a reader of the screen hears it
    if (before.current === at) return
    before.current = at
    page.current?.focus({ preventScroll: true })
    if ((page.current?.getBoundingClientRect().top ?? 0) < 0) page.current?.scrollIntoView()
  }, [at])

  const folder = data?.folder ?? ''
  const paths = useMemo(() => new Set(data?.pages.map((p) => p.path)), [data])
  const href = (target: string) => (paths.has(`${target}.md`) ? hrefOf(`${target}.md`, folder) : null)
  const groups = useMemo(() => {
    const g = new Map<string, DocPage[]>(), text = q.trim().toLowerCase()
    for (const p of data?.pages ?? []) {
      if (!`${p.title} ${p.path}`.toLowerCase().includes(text)) continue
      const dir = short(p.path, folder).split('/').slice(0, -1).join('/')
      g.set(dir, [...(g.get(dir) ?? []), p])
    }
    return [...g]
  }, [data, folder, q])

  const download = async () => {
    setBusy(true); setError(null)
    try {
      const url = URL.createObjectURL(await api.documentationZip())
      const a = document.createElement('a')
      a.href = url
      a.download = 'homelab-documentation.zip'
      a.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 10000)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  if (!data) return error ? <><header className="page-head"><h1>Documentation</h1></header><ErrorBox error={error} /></> : <PageSkeleton title="Documentation" />
  const shown = at ? data.pages.find((p) => short(p.path, folder) === at) : data.pages[0]
  const only = data.pages.length <= 1 && data.held.length === 0
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Documentation</h1>
          <p>Your homelab as linked notes for Obsidian, written from what is set up here.</p>
        </div>
        <button className="primary" disabled={busy || data.pages.length === 0} onClick={download}><Icon name="download" />{busy ? 'Packing…' : 'Download ZIP'}</button>
      </header>
      <ErrorBox error={error} />
      {data.held.length > 0 && <Held held={data.held} />}
      <NotesFolder />
      {only && <p className="muted">There is nothing to write about yet. <a href="#/vms/new">Create the first machine</a></p>}
      <div className="split code-split doc-split">
        <Card>
          <button className="tree-toggle" aria-expanded={open} aria-controls="doc-pages" onClick={() => setOpen(!open)}><Icon name="folder" size={15} />{open ? 'Hide the pages' : 'All pages'}<Icon name={open ? 'up' : 'down'} size={14} /></button>
          <nav className={open ? 'tree open' : 'tree'} id="doc-pages" aria-label="Pages">
            <input className="search" type="search" placeholder="Find a page" aria-label="Find a page" value={q} onChange={(e) => setQ(e.target.value)} />
            {groups.length === 0 && <p className="muted small">No page matches.</p>}
            {groups.map(([dir, list]) => (
              <div key={dir}>
                {dir && <div className="tree-dir"><Icon name="folder" size={14} />{dir}</div>}
                {list.map((p) => <a key={p.path} className={p === shown ? 'tree-file active' : 'tree-file'} href={hrefOf(p.path, folder)} aria-current={p === shown ? 'page' : undefined} onClick={() => setOpen(false)}>{p.title}</a>)}
              </div>
            ))}
          </nav>
        </Card>
        <div ref={page} tabIndex={-1} className="card doc-page" role="region" aria-label={shown?.title ?? 'Page'}>
          {shown ? (
            <>
              <p className="doc-path muted small"><span className="mono">{shown.path}</span>{SOURCE[shown.kind] && <a href={SOURCE[shown.kind](shown.id)}>Open in Proxer</a>}</p>
              <Markdown text={shown.text} href={href} />
            </>
          ) : <p className="muted">There is no page “{at}”. <a href="#/documentation">Go to the overview</a></p>}
        </div>
      </div>
    </>
  )
}
