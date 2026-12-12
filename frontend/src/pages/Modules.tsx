import { useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, CodeBlock, ErrorBox } from '../components/ui'
import { go } from '../router'
import type { Module, ModuleDetail } from '../types'

export default function Modules({ selected }: { selected?: string }) {
  const [mods, setMods] = useState<Module[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.modules().then(setMods).catch((e) => setError(e.message)) }, [])

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Modules</h1>
          <p className="muted">Lightweight, role-like building blocks for guests. Built-in ones ship with Proxer; add your own as <code>modules/&lt;id&gt;/module.yaml</code> in the workspace (same id = override). Every step checks first and only changes what differs.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      <div className="split code-split">
        <Card>
          {mods.map((m) => (
            <button key={m.id} className={m.id === selected ? 'job-row active' : 'job-row'} onClick={() => go(`/modules/${m.id}`)}>
              <strong>{m.name}</strong> {m.source === 'workspace' && <Badge tone="busy">yours</Badge>} {m.errors.length > 0 && <Badge tone="bad">invalid</Badge>}
              <div className="muted small">{m.category} · {m.id}</div>
            </button>
          ))}
        </Card>
        {selected ? <ModuleView key={selected} id={selected} /> : <Card><p className="muted">Pick a module to see its inputs, steps and file.</p></Card>}
      </div>
    </>
  )
}

function ModuleView({ id }: { id: string }) {
  const [m, setM] = useState<ModuleDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.module(id).then(setM).catch((e) => setError(e.message)) }, [id])
  if (!m) return <Card><ErrorBox error={error} /></Card>
  const inputs = Object.entries(m.inputs)
  return (
    <div className="stack">
      <Card title={`${m.name} (${m.id})`} actions={<Badge>{m.source}</Badge>}>
        <p className="muted">{m.description}</p>
        <div className="specs">
          <span>OS: {m.os.join(', ') || 'any'}</span>
          {m.requires.length > 0 && <span>needs: {m.requires.join(', ')}</span>}
          <span>order {m.order}</span><span>v{m.version}</span>
        </div>
        {m.errors.length > 0 && <div className="error">{m.errors.map((e) => <div key={e}>{e}</div>)}</div>}
        {inputs.length > 0 && (
          <table className="table">
            <thead><tr><th>Input</th><th>Type</th><th>Default</th><th>Label</th></tr></thead>
            <tbody>
              {inputs.map(([k, v]) => (
                <tr key={k}><td><code>{k}</code>{v.required ? ' *' : ''}</td><td>{v.type}</td>
                  <td className="small"><code>{v.type === 'secret' ? '' : JSON.stringify(v.default)?.slice(0, 60)}</code></td><td className="small">{v.label}</td></tr>
              ))}
            </tbody>
          </table>
        )}
        <h4 className="muted">Steps</h4>
        <ol className="small">{m.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
        {m.files.length > 1 && <p className="muted small">Files: {m.files.join(', ')}</p>}
      </Card>
      <Card title="module.yaml"><CodeBlock code={m.yaml} /></Card>
    </div>
  )
}
