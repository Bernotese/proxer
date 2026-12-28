import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { useRole } from '../me'
import type { NotesFolderStatus, NotesFolderTest } from '../types'
import { ask } from './Confirm'
import { Icon } from './icons'
import { Card, ErrorBox, Field, Led, Modal } from './ui'

const time = (at: number) => new Date(at * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const count = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`
const WHY: Record<Why, string> = {
  changed: 'changed by hand', there: 'a file that Proxer did not write', deleted: 'deleted by hand', gone: 'not part of the documentation any more, but changed by hand',
}
const USE = "Use Proxer's version"
type Why = NotesFolderStatus['waiting'][number]['why']
const take = (why: Why) => (why === 'gone' ? 'Move it to the archive' : USE)
const keep = (why: Why) => (why === 'deleted' ? 'Leave it out' : 'Keep mine')

/** What a test of the folder found, in one line. */
export function found(t: NotesFolderTest): string {
  if (!t.ok) return t.message
  const start = `Proxer can write there as ${t.owner}.`
  if (t.empty) return `${start} The folder is empty: is it the right one, and is it mounted?`
  return `${start} ${t.obsidian ? 'It is an Obsidian vault.' : 'Obsidian has not opened it as a vault yet.'}${t.homelab ? ' It has a folder “Homelab” already: files in it that Proxer did not write stay as they are.' : ''}`
}

/** The lamp and the sentence about the last attempt. */
export function state(s: NotesFolderStatus): { tone: 'ok' | 'bad' | 'busy' | 'off' | 'warn'; text: string } {
  if (!s.enabled) return { tone: 'off', text: 'Switched off' }
  if (s.writing) return { tone: 'busy', text: 'Writing…' }
  if (s.last && !s.last.ok) return { tone: s.last.kind === 'off' ? 'warn' : 'bad', text: s.last.message }
  if (s.pending || !s.last) return { tone: 'busy', text: 'Writes in a moment' }
  const { written, archived } = s.last
  const did = [written ? `${count(written, 'page')} written` : '', archived ? `${archived} archived` : ''].filter(Boolean).join(', ')
  return { tone: s.waiting.length ? 'warn' : 'ok', text: `Up to date${s.waiting.length ? `, except ${count(s.waiting.length, 'page')}` : ''}${did ? ` (last time: ${did})` : ''}` }
}

function Choose({ s, onClose, onSaved }: { s: NotesFolderStatus; onClose: () => void; onSaved: (s: NotesFolderStatus) => void }) {
  const [machine, setMachine] = useState(s.machine ?? '')
  const [path, setPath] = useState(s.path)
  const [test, setTest] = useState<NotesFolderTest | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = async (what: string, fn: () => Promise<void>) => {
    setBusy(what); setError(null)
    try { await fn() } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  const look = async () => { const t = await api.testNotesFolder(machine, path); setTest(t); return t.ok }
  const save = () => run('save', async () => { if (await look()) { onSaved(await api.saveNotesFolder({ enabled: true, machine, path })); onClose() } })
  const off = () => run('off', async () => { onSaved(await api.saveNotesFolder({ enabled: false, machine: s.machine, path: s.path })); onClose() })
  const ready = !!machine && path.startsWith('/') && path.length > 1 && !busy
  const moved = !!s.machine && (machine !== s.machine || path.replace(/\/+$/, '') !== s.path)
  return (
    <Modal title="Folder for the documentation" onClose={onClose}>
      <ErrorBox error={error} />
      <form className="form" onSubmit={(e) => { e.preventDefault(); if (ready) void save() }}>
        <Field label="Machine">
          <select value={machine} onChange={(e) => { setMachine(e.target.value); setTest(null) }}>
            <option value="">Choose a machine</option>
            {s.machine && !s.machines.some((m) => m.name === s.machine) && <option value={s.machine}>{s.machine} (not available)</option>}
            {s.machines.map((m) => <option key={m.name} value={m.name}>{m.name}{m.kind === 'host' ? ' (physical host)' : m.kind === 'container' ? ' (container)' : ''}</option>)}
          </select>
        </Field>
        <Field label="Folder of the vault" hint="It has to exist. Proxer writes only in the folder “Homelab” in it.">
          <input className="mono" value={path} placeholder="/srv/notes/vault" spellCheck={false} autoCapitalize="off" onChange={(e) => { setPath(e.target.value); setTest(null) }} />
        </Field>
        {moved && <p className="muted small">What is in the old folder stays there.</p>}
        {test && <p className={test.ok ? 'ok-text small' : 'bad-text small'} role="status">{found(test)}</p>}
        <div className="row gap wrap">
          <button type="submit" className="primary" disabled={!ready}>{busy === 'save' ? 'Testing…' : s.enabled ? 'Save' : 'Switch on'}</button>
          <button type="button" disabled={!ready} onClick={() => void run('test', async () => { await look() })}>{busy === 'test' ? 'Testing…' : 'Test'}</button>
          {s.enabled && <button type="button" disabled={!!busy} onClick={() => void off()}>Switch off</button>}
        </div>
      </form>
    </Modal>
  )
}

/** The folder on a machine the pages are written to: set up by an admin, its state for everybody. */
export default function NotesFolder() {
  const { admin } = useRole()
  const [s, setS] = useState<NotesFolderStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const load = useCallback(() => api.notesFolder().then(setS).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { void load() }, [load])
  const moving = !!s?.enabled && (s.writing || s.pending || !s.last)
  useEffect(() => {
    if (!s?.enabled) return
    const t = window.setInterval(load, moving ? 2500 : 30000)
    return () => window.clearInterval(t)
  }, [s?.enabled, moving, load])

  if (!s) return <ErrorBox error={error} />
  if (!s.enabled && !admin) return null
  const act = async (fn: () => Promise<NotesFolderStatus>) => {
    setBusy(true); setError(null)
    try { setS(await fn()) } catch (e) { setError((e as Error).message); await load() } finally { setBusy(false) }
  }
  const again = async () => {
    if (await ask(`Write all pages again? Do this only when the folder is mounted and the pages were removed on purpose. Pages you deleted by hand come back as well.`, { action: 'Write all pages' })) await act(() => api.writeNotesFolder(true))
  }
  const use = async (paths: string[], action = USE) => {
    if (await ask(`${action}? What is there now moves to “Homelab/Archive” in the vault.`, { action })) await act(() => api.choosePages(paths, false))
  }
  const { tone, text } = state(s)
  const dialog = open && <Choose s={s} onClose={() => setOpen(false)} onSaved={setS} />
  if (!s.machine) {
    return (
      <Card className="notes-folder">
        <div className="notes-folder-head"><span>Proxer can keep these pages up to date in a vault on one of your machines.</span>
          <button onClick={() => setOpen(true)}><Icon name="folder" />Choose a folder</button></div>
        <ErrorBox error={error} />{dialog}
      </Card>
    )
  }
  return (
    <Card className="notes-folder">
      <div className="notes-folder-head">
        <div>
          <div className="notes-folder-place"><strong>{s.machine}</strong> <span className="mono">{s.path}/Homelab</span></div>
          <div className="small notes-folder-state" role="status"><Led tone={tone} /><div><span className={tone === 'bad' ? 'bad-text' : undefined}>{text}</span>{' '}
            {s.enabled && s.last && !s.writing && <span className="muted">{time(s.last.at)}{!s.last.ok && s.next ? `, next attempt ${time(s.next)}` : ''}</span>}</div></div>
        </div>
        {admin && (
          <div className="row gap wrap">
            {s.enabled && s.last?.kind === 'gone' && <button disabled={busy} onClick={again}>Write all pages again</button>}
            {s.enabled && <button disabled={busy || s.writing} onClick={() => act(() => api.writeNotesFolder())}>{busy ? 'Writing…' : 'Write now'}</button>}
            <button disabled={busy} onClick={() => setOpen(true)}>Change</button>
          </div>
        )}
      </div>
      <ErrorBox error={error !== s.last?.message ? error : null} />
      {s.enabled && s.left.length > 0 && (
        <div className="error doc-held" role="alert"><Icon name="alert" />
          <div><strong>An older version in the vault may hold the value of a secret</strong>
            <ul>{s.left.map((p) => <li key={p}>{p}</li>)}</ul>Proxer leaves it there. Look at it and delete it yourself.</div>
        </div>
      )}
      {s.enabled && s.waiting.length > 0 && (
        <div className="notes-folder-list">
          <h4>{s.waiting.length === 1 ? 'One page waits for you' : `${s.waiting.length} pages wait for you`}</h4>
          <ul>{s.waiting.map((w) => (
            <li key={w.path}><span><span className="mono">{w.path}</span><span className="muted small">{WHY[w.why]}</span></span>
              {admin && <span className="row gap wrap"><button className="small" disabled={busy} aria-label={`${take(w.why)}: ${w.path}`} onClick={() => use([w.path], take(w.why))}>{take(w.why)}</button>
                <button className="small" disabled={busy} aria-label={`${keep(w.why)}: ${w.path}`} onClick={() => act(() => api.choosePages([w.path], true))}>{keep(w.why)}</button></span>}</li>
          ))}</ul>
          {admin && s.waiting.length > 1 && <div className="row gap wrap"><button className="small" disabled={busy} onClick={() => use(s.waiting.map((w) => w.path))}>Use Proxer's version of all</button>
            <button className="small" disabled={busy} onClick={() => act(() => api.choosePages(s.waiting.map((w) => w.path), true))}>Leave all as they are</button></div>}
        </div>
      )}
      {s.enabled && s.mine.length > 0 && (
        <details className="notes-folder-list"><summary>{s.mine.length === 1 ? 'You keep one page' : `You keep ${s.mine.length} pages`}</summary>
          <ul>{s.mine.map((p) => (
            <li key={p}><span className="mono">{p}</span>{admin && <button className="small" disabled={busy} aria-label={`${USE}: ${p}`} onClick={() => use([p])}>{USE}</button>}</li>
          ))}</ul>
        </details>
      )}
      {dialog}
    </Card>
  )
}
