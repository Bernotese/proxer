import { useState, type ReactNode } from 'react'
import { ask } from './Confirm'
import { Led } from './ui'

/**
 * What is written in a connection and could be steps of a job, with the button that moves it. `count` 0: only what the
 * last move did. `move` does it and brings the page up to date; it says so when only the second part failed.
 */
export function MoveToJob({ count, what, job, where, disabled, move }: {
  count: number; what: [string, string]; job: string; where: string; disabled?: boolean; move: () => Promise<number>
}) {
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<ReactNode>(null)
  const [error, setError] = useState<string | null>(null)
  const start = async () => {
    if (!await ask(`Move the ${what[1]} of this connection into the job ${job}? What is wanted stays the same, so nothing changes on ${where}.`, { action: 'Move' })) return
    setBusy(true); setError(null)
    try {
      const n = await move()
      setDone(<>{n === 1 ? 'One entry' : `${n} entries`} moved into the job <a href={`#/jobs/def/${job}`}>{job}</a>. Nothing changed on {where}.</>)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <>
      {done && <p className="status-line" role="status"><Led tone="ok" /><span>{done}</span></p>}
      {error && <div className="error" role="alert">{error}</div>}
      {count > 0 && (
        <p className="needs-module"><Led tone="none" /><span className="grow">{count === 1 ? `One ${what[0]} is` : `${count} ${what[1]} are`} written in this connection, not in a job. They keep working. In a job you see them next to everything else that is rolled out.</span>
          <button className="small" disabled={busy || disabled} onClick={start}>Move into a job…</button></p>
      )}
    </>
  )
}
