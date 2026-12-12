import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Card, CodeBlock, ErrorBox } from '../components/ui'
import { go } from '../router'

export default function CodeBrowser({ initial }: { initial: string }) {
  const [files, setFiles] = useState<string[]>([])
  const [content, setContent] = useState('')
  const [error, setError] = useState<string | null>(null)
  const selected = initial || 'terraform/versions.tf'

  useEffect(() => { api.files().then(setFiles).catch((e) => setError(e.message)) }, [])
  useEffect(() => {
    api.file(selected).then((f) => setContent(f.content)).catch((e) => { setContent(''); setError(e.message) })
  }, [selected])

  const groups = useMemo(() => {
    const g: Record<string, string[]> = {}
    files.forEach((f) => {
      const dir = f.includes('/') ? f.slice(0, f.lastIndexOf('/')) : '/'
      ;(g[dir] ??= []).push(f)
    })
    return g
  }, [files])

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Infrastructure code</h1>
          <p className="muted">The workspace git repository, exactly as Terraform and Ansible see it. Push it anywhere; it is plain IaC.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      <div className="split code-split">
        <Card>
          <div className="tree">
            {Object.entries(groups).map(([dir, fs]) => (
              <div key={dir}>
                <div className="tree-dir">{dir === '/' ? 'workspace' : dir}/</div>
                {fs.map((f) => (
                  <button key={f} className={f === selected ? 'tree-file active' : 'tree-file'} onClick={() => { setError(null); go(`/code/${f}`) }}>
                    {f.split('/').pop()}
                  </button>
                ))}
              </div>
            ))}
          </div>
        </Card>
        <Card title={selected}><CodeBlock code={content} /></Card>
      </div>
    </>
  )
}
