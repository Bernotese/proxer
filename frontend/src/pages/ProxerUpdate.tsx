import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { api } from '../api'
import { Icon } from '../components/icons'
import { headline, updateRows } from '../components/updateCheck'
import { Card, ErrorBox, Led, Modal, PageSkeleton, ReadOnlyNote } from '../components/ui'
import { useRole } from '../me'
import { noteRelease } from '../proxerUpdate'
import { isAway, keepAsking } from '../reconnect'
import { reloadApp } from '../router'
import type { UpdateBreaking, UpdateRelease, UpdateRun, UpdateStatus } from '../types'

const TONE = { ok: 'ok', warn: 'warn-item', bad: 'bad', none: '' } as const
const MARK = { ok: 'ok', warn: 'attention', bad: 'problem', none: 'no status' } as const
const LONG_AWAY_MS = 5 * 60_000
const goes = (r: UpdateRun | null) => r?.state === 'requested' || r?.state === 'running'

/** Proxer itself: whether there is a newer release, what changes with it, and the update (docs/user-guide.md, section 14). */
export default function ProxerUpdate() {
  const { me, admin, role } = useRole()
  const [st, setSt] = useState<UpdateStatus | null>(null)
  const [run, setRun] = useState<UpdateRun | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [asking, setAsking] = useState(false)
  const load = useCallback(async (lookup: boolean) => {
    const s = await api.updateStatus(lookup)
    setSt(s); setError(null); noteRelease(s)
    return s
  }, [])
  useEffect(() => { load(false).catch((e) => setError((e as Error).message)) }, [load])
  useEffect(() => { if (admin) api.updateRun().then((r) => setRun((now) => now ?? r)).catch((e) => setError((e as Error).message)) }, [admin])
  const look = async () => {
    setBusy(true)
    try { await load(true) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const ended = useCallback((r: UpdateRun) => {
    if (r.state === 'succeeded') { reloadApp(); return }  // this page is still the one of the version before
    setRun(r)
    load(false).catch(() => {})
  }, [load])

  if (run && goes(run)) return <Progress first={run} onEnd={ended} />
  if (!st) return error ? <ErrorBox error={error} /> : <PageSkeleton title="Proxer update" />
  const head = headline(st), waits = st.target.state === 'update'
  // what the page says anyway is no obstacle worth a line
  const blockers = st.start.blockers.filter((b) => b.id !== 'current' && b.id !== 'target')
  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row"><h1>Proxer update</h1>
            <div className="page-facts">
              <span className="fact">installed <strong>{st.installed.version}</strong></span>
              {st.remote.at && <span className="fact">checked {new Date(st.remote.at).toLocaleString()}</span>}
            </div>
          </div>
        </div>
        {st.remote.possible && <button onClick={look} disabled={busy} title="Asks the repository for its releases. Nothing is installed.">{busy ? 'Checking…' : 'Check for updates'}</button>}
      </header>
      <ErrorBox error={error} />
      <div className="stack">
        {run && <LastUpdate run={run} />}
        <Card title={<><Led tone={head.tone === 'none' ? 'off' : head.tone} /> {head.text}</>}
          actions={waits && admin ? <button className="primary" disabled={!st.start.possible} onClick={() => setAsking(true)}><Icon name="updates" />Update now</button> : undefined}>
          {!waits && <p className="muted">{st.target.detail}</p>}
          {waits && <p>{breakingText(st.changes.breaking)}</p>}
          {blockers.length > 0 && (
            <div className="warn small"><strong>It cannot be updated from here now.</strong>
              <ul className="plain-list">{blockers.map((b) => <li key={b.id}>{b.text}</li>)}</ul></div>
          )}
          {waits && me && !admin && <ReadOnlyNote role={role} what="an admin starts the update" />}
        </Card>
        {waits && st.changes.breaking.state !== 'none' && (
          <Card title="Breaking changes"><Breaking b={st.changes.breaking} /></Card>
        )}
        {waits && (
          <Card title="What changes" actions={st.changes.compare_url ? <a href={st.changes.compare_url} target="_blank" rel="noreferrer">Every change in the repository</a> : undefined}>
            {st.changes.reason && <p className="muted small">{st.changes.reason}</p>}
            {st.changes.releases.map((r) => <Release key={r.version} r={r} />)}
          </Card>
        )}
        <Card title="This installation">
          <ul className="checks">
            {updateRows(st).map((r) => (
              <li key={r.id} className={TONE[r.tone]}>
                <span className="mark" aria-label={MARK[r.tone]}>{MARK[r.tone]}</span>
                <div>
                  <div>{r.label}{r.value && <span className="muted">: {r.value}</span>}</div>
                  {r.hint && <div className="muted small">{r.hint}</div>}
                </div>
              </li>
            ))}
          </ul>
        </Card>
        <section className="card"><details className="card-fold"><summary><h2>In a terminal</h2><span className="muted small">update and go back by hand</span></summary>
          <ul className="checks">
            {st.procedure.steps.map((p) => (
              <li key={p.command}><div>
                <div><code>{p.command}</code></div>
                <div className="muted small">{p.where}: {p.what}.</div>
              </div></li>
            ))}
          </ul>
          <p className="small"><a href={st.procedure.docs} target="_blank" rel="noreferrer">Updating Proxer in the user guide</a></p>
        </details></section>
      </div>
      {asking && <Confirm onClose={() => setAsking(false)} load={load} onStarted={(r) => { setAsking(false); setRun(r) }} />}
    </>
  )
}

const list = (all: string[]) => all.length > 1 ? `${all.slice(0, -1).join(', ')} and ${all.at(-1)}` : all[0] ?? ''

function breakingText(b: UpdateBreaking): string {
  if (b.state === 'none') return 'The release notes name no breaking changes.'
  if (b.state === 'some') return `${b.items.length} breaking ${b.items.length === 1 ? 'change' : 'changes'}: read ${b.items.length === 1 ? 'it' : 'them'} before you update.`
  return 'Whether there are breaking changes is not known.'
}

function Breaking({ b }: { b: UpdateBreaking }) {
  return (
    <>
      {b.state === 'unknown' && <p className="warn-text">{b.unread.length
        ? `Not known for ${list(b.unread)}: the release notes could not be read. Read them on the page of the releases first.`
        : 'Not known: the release notes could not be read.'}</p>}
      {b.items.length > 0 && <ul className="release-notes">{b.items.map((i, n) => <li key={n}><strong>{i.version}</strong> {i.text}</li>)}</ul>}
    </>
  )
}

/** The notes of one release, as text: they come from outside. */
function Release({ r }: { r: UpdateRelease }) {
  return (
    <section className="release">
      <h3>{r.url ? <a href={r.url} target="_blank" rel="noreferrer">Proxer {r.version}</a> : `Proxer ${r.version}`}
        {r.published && <span className="muted small"> {new Date(r.published).toLocaleDateString()}</span>}</h3>
      {r.breaking.length > 0 && <p className="warn-text small">With breaking changes, see above.</p>}
      {r.sections.map((s, n) => (
        <div key={n}>
          {s.title && <h4>{s.title}</h4>}
          {inOrder(s.items)}
        </div>
      ))}
      {r.sections.length === 0 && r.breaking.length === 0 && <p className="muted">{r.notes_available ? 'This release lists no changes.' : 'Release notes not available.'}</p>}
    </section>
  )
}

/** Paragraphs and lists as they were written. */
function inOrder(items: UpdateRelease['sections'][number]['items']): ReactNode[] {
  const out: ReactNode[] = []
  for (let i = 0; i < items.length;) {
    if (!items[i].item) { out.push(<p key={i}>{items[i].text}</p>); i++; continue }
    const from = i
    while (i < items.length && items[i].item) i++
    out.push(<ul key={from} className="release-notes">{items.slice(from, i).map((x, n) => <li key={n}>{x.text}</li>)}</ul>)
  }
  return out
}

/** The answer to the start got lost: whether it started is asked, not guessed, and never started twice. */
const askWhether = () => new Promise<UpdateRun | null>((resolve) => {
  const end = (r: UpdateRun | null) => { stop(); window.clearTimeout(limit); resolve(r) }
  const limit = window.setTimeout(() => end(null), 60_000)
  const stop = keepAsking(api.updateRun, (r) => { if (r) end(r) }, () => end(null))
})

/** Asks once more, with what the repository says right now: a release may have come since the page was opened. */
function Confirm({ onClose, load, onStarted }: { onClose: () => void; load: (lookup: boolean) => Promise<UpdateStatus>; onStarted: (r: UpdateRun) => void }) {
  const [st, setSt] = useState<UpdateStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [read, setRead] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let stop = false
    load(true).then((s) => { if (!stop) setSt(s) }).catch((e) => { if (!stop) setError((e as Error).message) })
    return () => { stop = true }
  }, [load])
  const b = st?.changes.breaking, to = st?.target.version
  const good = !!st?.start.possible && !!to && (b?.state === 'none' || read)
  const start = async () => {
    if (!good || busy) return
    setBusy(true); setError(null)
    try { onStarted(await api.startUpdate(to, b!.mark, read)) } catch (e) {
      if (isAway(e)) {
        const r = await askWhether()
        if (goes(r)) { onStarted(r!); return }
      }
      setError((e as Error).message)
      setRead(false)
      try { setSt(await load(false)) } catch { /* the reason is on the screen */ }
      setBusy(false)
    }
  }
  return (
    <Modal className="narrow" title={to ? `Update Proxer to ${to}?` : 'Update Proxer?'} onClose={() => { if (!busy) onClose() }}>
      <div className="stack">
        <ErrorBox error={error} />
        {!st && !error && <p className="muted" role="status">Asking the repository…</p>}
        {st && !st.start.possible && <ul className="plain-list warn-text">{st.start.blockers.map((x) => <li key={x.id}>{x.text}</li>)}</ul>}
        {st?.start.possible && b && (
          <>
            <p>From <strong>{st.installed.version}</strong> to <strong>{to}</strong>.</p>
            {b.state === 'none' ? <p>{breakingText(b)}</p> : (
              <div className="warn">
                <strong>Breaking changes</strong>
                <Breaking b={b} />
                <label className="check"><input type="checkbox" checked={read} disabled={busy} onChange={(e) => setRead(e.target.checked)} /> {b.state === 'some' ? 'I have read them and want to update' : 'I know that there may be some and want to update'}</label>
              </div>
            )}
            <ul className="release-notes">
              <li>Proxer is offline for about a minute. No run starts until the update is done.</li>
              <li>Your machines are not touched and keep running.</li>
              <li>A rollback point is saved first. If the update fails, Proxer goes back to {st.installed.version} by itself.</li>
              <li>No snapshot of the container is made here. If you want one, make it on Proxmox first.</li>
            </ul>
          </>
        )}
      </div>
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button type="button" disabled={busy} onClick={onClose}>Cancel</button>
        <button type="button" className="primary" disabled={!good || busy} onClick={() => void start()}>{busy ? 'Starting…' : to ? `Update to ${to}` : 'Update'}</button>
      </div>
    </Modal>
  )
}

/** The update while it goes. Proxer stops in the middle of it, so no answer is part of it: the page asks on. */
function Progress({ first, onEnd }: { first: UpdateRun; onEnd: (r: UpdateRun) => void }) {
  const [run, setRun] = useState(first)
  const [away, setAway] = useState<'no' | 'yes' | 'long'>('no')
  const [error, setError] = useState<string | null>(null)
  const log = useRef<HTMLPreElement>(null)
  useEffect(() => {
    let since = 0
    return keepAsking(api.updateRun, (r) => {
      setError(null)
      if (!r) { since ||= Date.now(); setAway(Date.now() - since > LONG_AWAY_MS ? 'long' : 'yes'); return }
      since = 0; setAway('no')
      if (goes(r)) setRun(r); else onEnd(r)
    }, (e) => setError(e.message))
  }, [onEnd])
  useEffect(() => { const el = log.current; if (el) el.scrollTop = el.scrollHeight }, [run.log])
  const step = away !== 'no' ? 'Proxer restarts' : run.state === 'requested' ? 'Waiting for the update to start' : run.step || 'Working'
  return (
    <>
      <header className="page-head"><div><h1>Proxer update</h1></div></header>
      <ErrorBox error={error} />
      <Card title={<><Led tone="busy" /> Updating {run.from} to {run.to}</>}>
        <p role="status"><strong>{step}</strong></p>
        {away === 'long'
          ? <p className="warn-text">Proxer has not answered for more than five minutes. In the container, <code>journalctl -u proxer-self-update</code> says how the update goes. If it does not go on, restart the container and open this page again. If Proxer does not start any more, <code>proxer-rollback</code> goes back to the newest rollback point: it names the version and the date and asks first.</p>
          : <p className="muted">{away === 'yes' ? 'It does not answer for a moment. This page goes on by itself.' : 'You can close this page: the update goes on without it.'}</p>}
        {run.log && <pre ref={log} className="code log" tabIndex={0} aria-label="Log of the update">{run.log}</pre>}
      </Card>
    </>
  )
}

const DAY = 24 * 3600
/** How the last update from here ended. A success is news for a day, a failure until another update worked. */
function LastUpdate({ run }: { run: UpdateRun }) {
  const [now] = useState(() => Date.now() / 1000)
  const at = run.finished ?? run.started
  const when = at ? new Date(at * 1000).toLocaleString() : ''
  const good = run.state === 'succeeded'
  if (run.state === 'idle' || goes(run) || (good && (run.installed !== run.to || now - (at ?? 0) > DAY))) return null
  // another version is there since: it was updated in a terminal
  const half = run.rollback === 'failed' || (run.state === 'interrupted' && !!run.point)
  if (!good && run.installed !== run.from && !(half && run.installed === run.to)) return null
  const back = <code>proxer-rollback{run.point && ` ${run.point}`}</code>
  const title = good ? `Proxer was updated to ${run.to}` : run.state === 'refused' ? `The update to ${run.to ?? 'a new version'} was refused`
    : run.state === 'interrupted' ? `The update to ${run.to} was cut off` : `The update to ${run.to} failed`
  return (
    <Card title={<><Led tone={good ? 'ok' : 'bad'} /> {title}</>} actions={<span className="muted small">{when}</span>}>
      {good ? <p>It was {run.from} before. {back} in the container goes back and replaces everything saved in Proxer since the update.</p> : (
        <>
          {run.error && <p>{run.error[0].toUpperCase() + run.error.slice(1)}</p>}
          {run.rollback === 'done' && <p className="ok-text">Proxer went back to {run.from} by itself.</p>}
          {run.rollback === 'failed' && <p className="bad-text">Going back to {run.from} failed as well. Run {back} in the container.</p>}
          {run.rollback === 'none' && run.state === 'failed' && <p>Proxer {run.installed} runs on.</p>}
        </>
      )}
      {run.log && <details open={!good && run.rollback === 'failed'}><summary className="muted small">Log of the update</summary><pre className="code log" tabIndex={0}>{run.log}</pre></details>}
    </Card>
  )
}
