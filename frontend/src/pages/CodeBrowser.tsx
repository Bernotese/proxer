import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Card, CodeBlock, ErrorBox } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'

export default function CodeBrowser({ initial }: { initial: string }) {
  const [files, setFiles] = useState<string[]>([])
  const [content, setContent] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)  // the list of files on a narrow screen, where it is above the file
  const selected = initial || 'proxer.yaml'

  useEffect(() => { api.files().then(setFiles).catch((e) => setError(e.message)) }, [])
  useEffect(() => {
    api.file(selected).then((f) => setContent(f.content)).catch((e) => { setContent(''); setError(e.message) })
  }, [selected])

  const groups = useMemo(() => {
    const g: Record<string, string[]> = {}
    files.filter((f) => f.toLowerCase().includes(q.trim().toLowerCase())).forEach((f) => {
      const dir = f.includes('/') ? f.slice(0, f.lastIndexOf('/')) : '/'
      ;(g[dir] ??= []).push(f)
    })
    return g
  }, [files, q])

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Code</h1>
          <p>The workspace git repository: VMs, images, modules and schedules as plain YAML. Edit by hand or with an AI; see AGENTS.md.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      <div className="split code-split">
        <Card>
          <button className="tree-toggle" aria-expanded={open} aria-controls="files" onClick={() => setOpen(!open)}><Icon name="folder" size={15} />{open ? 'Hide the files' : 'Other files'}<Icon name={open ? 'up' : 'down'} size={14} /></button>
          <div className={open ? 'tree open' : 'tree'} id="files">
            <input className="search" type="search" placeholder="Find a file…" aria-label="Find a file" value={q} onChange={(e) => setQ(e.target.value)} />
            {files.length > 0 && Object.keys(groups).length === 0 && <p className="muted small">No file matches.</p>}
            {Object.entries(groups).map(([dir, fs]) => (
              <div key={dir}>
                <div className="tree-dir"><Icon name="folder" size={14} />{dir === '/' ? 'workspace' : dir}/</div>
                {fs.map((f) => (
                  <button key={f} className={f === selected ? 'tree-file active' : 'tree-file'} aria-current={f === selected ? 'true' : undefined} onClick={() => { setError(null); setOpen(false); go(`/code/${f}`) }}>
                    {f.split('/').pop()}
                  </button>
                ))}
              </div>
            ))}
          </div>
        </Card>
        <Card title={<span className="file-head"><Icon name="file" size={15} />{selected.includes('/') && <span className="crumb">{selected.slice(0, selected.lastIndexOf('/') + 1)}</span>}{selected.split('/').pop()}</span>}
          actions={<span className="muted small mono">{content ? `${content.replace(/\n$/, '').split('\n').length} lines` : ''}</span>}>
          <CodeBlock code={content} />
        </Card>
      </div>
    </>
  )
}
