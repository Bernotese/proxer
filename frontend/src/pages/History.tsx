import { useEffect, useState } from 'react'
import { api } from '../api'
import { Card, ErrorBox } from '../components/ui'
import type { Commit } from '../types'

export default function History() {
  const [commits, setCommits] = useState<Commit[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.history().then(setCommits).catch((e) => setError(e.message)) }, [])
  return (
    <>
      <header className="page-head">
        <div>
          <h1>History</h1>
          <p className="muted">Every change in the UI is a git commit in the workspace.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      <Card>
        <table className="table">
          <thead><tr><th>Commit</th><th>Change</th><th>Author</th><th>When</th></tr></thead>
          <tbody>
            {commits.map((c) => (
              <tr key={c.hash}><td><code>{c.hash}</code></td><td>{c.subject}</td><td>{c.author}</td><td className="muted">{new Date(c.date).toLocaleString()}</td></tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  )
}
