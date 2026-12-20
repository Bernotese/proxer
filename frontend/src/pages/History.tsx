import { useEffect, useState } from 'react'
import { api } from '../api'
import { Card, Empty, ErrorBox } from '../components/ui'
import type { Commit, PendingCommit } from '../types'

const day = (d: Date) => d.toLocaleDateString(undefined, { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' })

export default function History() {
  const [commits, setCommits] = useState<Commit[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingCommit[]>([])
  useEffect(() => {
    api.history().then(setCommits).catch((e) => setError(e.message))
    api.historyPending().then(setPending).catch(() => {})  // the log below still stands without it
  }, [])

  const days: [string, Commit[]][] = []
  for (const c of commits ?? []) {
    const d = day(new Date(c.date))
    const last = days[days.length - 1]
    if (last && last[0] === d) last[1].push(c); else days.push([d, [c]])
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>History</h1>
          <p>Every change made in the UI, through the API or by hand becomes a git commit in the workspace.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      {pending.length > 0 && (
        <div className="warn pending-commit" role="status">
          <strong>Saved locally, commit pending.</strong> {pending.length === 1 ? 'This change is' : 'These changes are'} in the workspace and in use, but git could not commit {pending.length === 1 ? 'it' : 'them'}, so {pending.length === 1 ? 'it is' : 'they are'} not in the list below yet. Proxer commits {pending.length === 1 ? 'it' : 'them'}, under the same author, with the next save, run or start. If that keeps failing, the system log says why.
          <ul>
            {pending.map((p, i) => (
              <li key={i}><span className="commit-subject">{p.message}</span> <span className="commit-meta">{p.author ?? 'Proxer'}: {p.paths.join(', ')}</span></li>
            ))}
          </ul>
        </div>
      )}
      <Card>
        {commits && commits.length === 0 && <Empty title="No commits yet">The first change you save becomes the first commit.</Empty>}
        {days.map(([d, list]) => (
          <section key={d}>
            <h4 className="day-head">{d}</h4>
            <ol className="commit-log">
              {list.map((c) => (
                <li key={c.hash}>
                  <span className="commit-dot" aria-hidden="true" />
                  <code className="commit-hash">{c.hash}</code>
                  <span className="commit-subject">{c.subject}</span>
                  <span className="commit-meta">{c.author}, {new Date(c.date).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}</span>
                </li>
              ))}
            </ol>
          </section>
        ))}
      </Card>
    </>
  )
}
