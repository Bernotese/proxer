import { useLastSave } from '../saveState'

/** Next to a save button, after a save that is committed: the commit, as a link to the history. While
 *  the commit is pending there is no commit to point to: <PendingCommitBar> says so on every page. */
export function SaveNote() {
  const last = useLastSave()
  if (last?.commit && !last.pending) return <span className="muted small" role="status">Commit <a href={`#/history/${last.commit}`} title="What this save changed"><code>{last.commit}</code></a></span>
  return null
}

/** For the whole app: saved changes are waiting for their commit. Stays until a later save is committed. */
export function PendingCommitBar() {
  const last = useLastSave()
  if (!last?.pending) return null
  return (
    <div className="warn pending-commit" role="status">
      <strong>Saved locally, commit pending.</strong> Your change is in the workspace and in use, but git could not commit it. Proxer commits it with the next save, run or start. <a href="#/history">History</a> lists what is waiting.
    </div>
  )
}
