import { useEffect, useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import type { RestorePreview, RestoreResult } from '../types'
import { editorOf } from '../workspacePaths'
import DocsLink from './DocsLink'
import { ErrorBox, Modal } from './ui'

/**
 * Brings one file back to the version a commit left: what would change first, then the question. It is a save of
 * today with the older content (history_api.py): one new commit, nothing removed, nothing rolled out.
 */
export default function RestoreVersion({ commit, path, onClose: close, onRestored }: {
  commit: string; path: string; onClose: () => void; onRestored: () => void
}) {
  const [preview, setPreview] = useState<RestorePreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<RestoreResult | null>(null)
  useEffect(() => {
    let old = false
    api.restorePreview(commit, path).then((p) => { if (!old) setPreview(p) }).catch((e) => { if (!old) setError(e.message) })
    return () => { old = true }
  }, [commit, path])
  const restore = async () => {
    setBusy(true); setError(null)
    try { setDone(await api.restoreVersion(commit, path)) } catch (e) { setError((e as Error).message) }
    setBusy(false)
  }
  const editor = editorOf(path)
  const title = `Restore ${path} as of ${commit.slice(0, 7)}`
  if (done) {
    const rolls = done.kind !== 'job'
    // the list is asked again when this closes: the new commit may push the one this dialog hangs on out of it
    const onClose = () => { close(); if (done.changed) onRestored() }
    return (
      <Modal key="done" className="narrow" title={done.changed ? 'Restored' : 'Nothing to restore'} onClose={onClose}>
        <div className="stack">
          {done.changed
            ? <p><code>{path}</code> is as it was at {done.from}{done.commit ? <>, in the new commit <a href={`#/history/${done.commit}`} onClick={onClose}>{done.commit}</a></> : done.pending ? ' (saved, commit pending)' : ''}. {rolls ? 'It is saved, not rolled out.' : 'The job runs with it from now on.'}</p>
            : <p><code>{path}</code> was like that already.</p>}
          <Notes title="Good to know" tone="warn-text" lines={done.warnings} />
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button onClick={onClose}>Close</button>
          {editor && <button onClick={() => { onClose(); window.location.hash = editor.href }}>Open {editor.label}</button>}
          {done.changed && rolls && <button className="primary" onClick={() => { onClose(); go('/rollout') }}>Review rollout</button>}
        </div>
      </Modal>
    )
  }
  const lines = preview?.diff ? preview.diff.split('\n') : []
  const stopped = !!preview && (preview.problems.length > 0 || preview.change === 'same')
  return (
    <Modal className="wide" title={title} stays onClose={() => { if (!busy) close() }}>
      <div className="stack">
        <ErrorBox error={error} />
        {!preview && !error && <p className="muted small" role="status">Loading…</p>}
        {preview && (
          <>
            <p>{preview.change === 'same' ? 'The file is like that already.'
              : preview.change === 'create' ? 'The file is not there today. It comes back as a new commit; nothing is rolled out.'
                : 'The file goes back to this version as a new commit; nothing is rolled out.'} <DocsLink to="history" /></p>
            <Notes title="This stops it" tone="bad-text" lines={preview.problems} />
            <Notes title="Good to know" tone="warn-text" lines={preview.warnings} />
            {lines.length > 0 && (
              <pre className="diff">
                {lines.map((l, i) => <span key={i} className={l.startsWith('@@') ? 'hunk' : l.startsWith('+') ? 'add' : l.startsWith('-') ? 'del' : undefined}>{l || ' '}</span>)}
              </pre>
            )}
            {preview.truncated && <p className="muted small">A large change: only the first part is shown.</p>}
            {lines.length > 0 && <p className="muted small">Red lines go, green lines come back. Values that look like credentials are masked.</p>}
          </>
        )}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button disabled={busy} onClick={close}>Cancel</button>
        <button className="primary" disabled={busy || !preview || stopped} onClick={restore}>{busy ? 'Restoring…' : 'Restore this version'}</button>
      </div>
    </Modal>
  )
}

function Notes({ title, tone, lines }: { title: string; tone: string; lines: string[] }) {
  if (!lines.length) return null
  return (
    <div className="small">
      <strong className={tone}>{title}</strong>
      <ul className="restore-notes">{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
    </div>
  )
}
