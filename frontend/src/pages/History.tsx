import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import RestoreVersion from '../components/RestoreVersion'
import { Badge, Card, Empty, ErrorBox } from '../components/ui'
import { commitText } from '../runWords'
import type { Commit, CommitDetail, CommitFile, PendingCommit } from '../types'
import { useRole } from '../me'
import { codeHref, editorOf, fileHistoryHref, restorable } from '../workspacePaths'

const day = (d: Date) => d.toLocaleDateString(undefined, { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' })
const STATUS_TONE = { added: 'ok', modified: 'neutral', deleted: 'bad' } as const

function FileDiff({ file, commit, onRestored }: { file: CommitFile; commit: string; onRestored: () => void }) {
  const lines = file.diff?.split('\n') ?? []
  const why = file.binary ? 'A binary file: its content is not shown.'
    : file.diff === null ? 'Not shown: this commit is too large to show every file. `git show` in the workspace has all of it.'
      : file.truncated ? 'A large change: only the first part is shown. `git show` in the workspace has all of it.' : null
  return (
    <details className="commit-file" open={lines.length > 0 && lines.length <= 40}>
      <summary>
        <code>{file.path}</code>
        <Badge tone={STATUS_TONE[file.status]}>{file.status}</Badge>
        {!file.binary && <span className="muted small">+{file.added} −{file.deleted}</span>}
      </summary>
      <FileLinks path={file.path} gone={file.status === 'deleted'} commit={commit} onRestored={onRestored} />
      {lines.length > 0 && (
        <pre className="diff">
          {lines.map((l, i) => <span key={i} className={l.startsWith('@@') ? 'hunk' : l.startsWith('+') ? 'add' : l.startsWith('-') ? 'del' : undefined}>{l || ' '}</span>)}
        </pre>
      )}
      {why && <p className="muted small">{why}</p>}
    </details>
  )
}

/** Where a file of a commit leads: the page that edits it, the file as it is now, the commits that changed it. */
function FileLinks({ path, gone, history = true, commit, onRestored }: {
  path: string; gone?: boolean; history?: boolean
  /** the commit whose version of the file can be brought back; `gone`: this commit deleted it, there is no version */
  commit?: string; onRestored?: () => void
}) {
  const editor = editorOf(path)
  const { canWrite } = useRole()
  const [restoring, setRestoring] = useState(false)
  return (
    <p className="small commit-file-links">
      {!gone && editor && <a href={editor.href}>Open {editor.label}</a>}
      {!gone && <a href={codeHref(path)}>The file as it is now</a>}
      {history && <a href={fileHistoryHref(path)}>History of this file</a>}
      {commit && !gone && canWrite && restorable(path) && <button className="link" onClick={() => setRestoring(true)}>Restore this version…</button>}
      {restoring && commit && <RestoreVersion commit={commit} path={path} onClose={() => setRestoring(false)} onRestored={() => onRestored?.()} />}
    </p>
  )
}

/** The files of one commit with their diff, and the runs that started from it. Read-only. */
function Detail({ hash, onRestored }: { hash: string; onRestored: () => void }) {
  const [detail, setDetail] = useState<CommitDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.commit(hash).then(setDetail).catch((e) => setError(e.message)) }, [hash])
  if (error) return <div className="commit-detail"><ErrorBox error={error} /></div>
  if (!detail) return <div className="commit-detail muted small">Loading…</div>
  return (
    <div className="commit-detail">
      {detail.runs.length > 0 && (
        <p className="small">
          {detail.runs.length === 1 ? 'Run' : 'Runs'} that started from this state:{' '}
          {detail.runs.map((r, i) => (
            <span key={r.id}>{i > 0 && ', '}<a href={`#/jobs/${r.id}`}>{r.job_def ?? r.action}{r.target ? ` ${r.target}` : ''}</a> <span className="muted">({r.status})</span></span>
          ))}
        </p>
      )}
      {detail.files.length === 0 && <p className="muted small">No file to show for this commit.</p>}
      {detail.files.map((f) => <FileDiff key={f.path} file={f} commit={detail.hash} onRestored={onRestored} />)}
      {detail.hidden > 0 && <p className="muted small">{detail.hidden} more {detail.hidden === 1 ? 'file is' : 'files are'} on a protected path and not shown.</p>}
      <p className="muted small">Values that look like credentials are masked.</p>
    </div>
  )
}

/** `open`: the hash (short or full) of a commit to show opened, from `#/history/<hash>`. `file`: only the commits that
 *  changed this file, from `#/history/file/<path>`. */
export default function History({ open, file }: { open?: string; file?: string }) {
  const [commits, setCommits] = useState(() => (file ? null : seen<Commit[]>('/api/history')))
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingCommit[]>([])
  const [opened, setOpened] = useState<Set<string>>(new Set())
  const [gone, setGone] = useState(false)
  const [restored, setRestored] = useState(0)  // a version came back: there is a new commit on top
  useEffect(() => {
    api.history(file).then(setCommits).catch((e) => setError(e.message))
    // a file that was deleted has a history and nothing to open
    if (file) api.files().then((all) => setGone(!all.includes(file))).catch(() => {})
    if (!file) api.historyPending().then(setPending).catch(() => {})  // the log below still stands without it
  }, [file, restored])
  const onRestored = () => setRestored((n) => n + 1)
  const linked = (c: Commit) => !!open && open.startsWith(c.hash)
  const toggle = (hash: string) => setOpened((s) => { const n = new Set(s); if (n.has(hash)) n.delete(hash); else n.add(hash); return n })
  // a linked commit that is older than the list below is shown on its own
  const older = !!open && !!commits && !commits.some(linked)

  const days: [string, Commit[]][] = []
  for (const c of commits ?? []) {
    const d = day(new Date(c.date))
    const last = days[days.length - 1]
    if (last && last[0] === d) last[1].push(c); else days.push([d, [c]])
  }

  return (
    <>
      <ErrorBox error={error} />
      {pending.length > 0 && (
        <div className="warn pending-commit" role="status">
          <strong>Saved locally, commit pending.</strong> {pending.length === 1 ? 'This change is' : 'These changes are'} in the workspace and in use, but git could not commit {pending.length === 1 ? 'it' : 'them'}, so {pending.length === 1 ? 'it is' : 'they are'} not in the list below yet. Proxer commits {pending.length === 1 ? 'it' : 'them'}, under the same author, with the next save, run or start. If that keeps failing, the system log says why.
          <ul>
            {pending.map((p, i) => (
              <li key={i}><span className="commit-subject">{commitText(p.message)}</span> <span className="commit-meta">{p.author ?? 'Proxer'}: {p.paths.join(', ')}</span></li>
            ))}
          </ul>
        </div>
      )}
      {file && (
        <p className="status-line">Only the commits that changed <code>{file}</code>, the last 30 of them. <a href="#/history">Show all changes</a></p>
      )}
      {file && <FileLinks path={file} history={false} gone={gone} />}
      {older && open && <Card title={`Commit ${open.slice(0, 7)}`}><Detail hash={open} onRestored={onRestored} /></Card>}
      <Card>
        {commits && commits.length === 0 && (file ? <Empty title="No commit changed this file">It may be new and not saved yet, or its name is another one.</Empty>
          : <Empty title="No commits yet">The first change you save becomes the first commit.</Empty>)}
        {days.map(([d, list]) => (
          <section key={d}>
            <h2 className="day-head">{d}</h2>
            <ol className="commit-log">
              {list.map((c) => {
                // the linked commit starts open; a click turns either state around
                const isOpen = linked(c) !== opened.has(c.hash)
                return (
                  <li key={c.hash}>
                    <span className="commit-dot" aria-hidden="true" />
                    <button className="commit-hash" aria-expanded={isOpen} title={isOpen ? 'Hide the changes' : 'Show the files and changes of this commit'} onClick={() => toggle(c.hash)}>{c.hash}</button>
                    <span className="commit-subject" title={c.subject}>{commitText(c.subject)}</span>
                    <span className="commit-meta">{c.author}, {new Date(c.date).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}</span>
                    {isOpen && <Detail hash={c.hash} onRestored={onRestored} />}
                  </li>
                )
              })}
            </ol>
          </section>
        ))}
      </Card>
    </>
  )
}
