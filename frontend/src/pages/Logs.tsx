import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Card, ErrorBox } from '../components/ui'
import type { LogLevel, LogLine } from '../types'

const LEVELS: LogLevel[] = ['debug', 'info', 'warning', 'error']
const time = (t: number) => new Date(t * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
const day = (t: number) => new Date(t * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })

/** The service's own log (admins): what Proxer did and what went wrong, newest at the bottom. */
export default function Logs() {
  const [lines, setLines] = useState<LogLine[]>([])
  const [level, setLevel] = useState<LogLevel>('info')
  const [active, setActive] = useState<LogLevel | null>(null)
  const [q, setQ] = useState('')
  const [follow, setFollow] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const last = useRef(0)

  useEffect(() => {
    let stop = false
    last.current = 0
    setLines([])
    const load = () => api.logs(level, last.current, q).then((r) => {
      if (stop) return
      setActive(r.level); setError(null)
      if (r.lines.length) {
        last.current = r.lines[r.lines.length - 1].seq
        setLines((cur) => [...cur, ...r.lines].slice(-r.size))
      }
    }).catch((e) => { if (!stop) setError(e.message) })
    const wait = setTimeout(load, q ? 300 : 0)
    const timer = follow ? setInterval(load, 3000) : undefined
    return () => { stop = true; clearTimeout(wait); clearInterval(timer) }
  }, [level, q, follow])

  useEffect(() => { if (follow && box.current) box.current.scrollTop = box.current.scrollHeight }, [lines, follow])

  const hidden = active && LEVELS.indexOf(active) > LEVELS.indexOf(level)
  return (
    <>
      <header className="page-head">
        <div>
          <h1>System log</h1>
          <p>What Proxer itself did and what went wrong: logins, API changes, jobs, schedules, Proxmox and SSH errors. The log of a single run is on its page under <a href="#/runs">Runs</a>.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      <Card title="Log" actions={
        <div className="row gap center syslog-tools">
          <div className="segmented" role="group" aria-label="Lowest level shown">
            {LEVELS.map((l) => <button key={l} className={l === level ? 'active' : ''} aria-pressed={l === level} onClick={() => setLevel(l)}>{l}</button>)}
          </div>
          <input className="log-filter" placeholder="filter lines…" aria-label="Filter lines" value={q} onChange={(e) => setQ(e.target.value)} />
          <label className="row center syslog-follow"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> follow</label>
        </div>
      }>
        {hidden && <p className="muted small">Proxer currently logs from <b>{active}</b> upwards, so there are no {level} lines. Change the log level under <a href="#/settings/engine">Settings</a>.</p>}
        <div ref={box} className="syslog" role="log" aria-live="off" tabIndex={0}>
          {lines.length === 0 && <div className="muted">No lines at this level{q ? ' that match the filter' : ''} since Proxer started.</div>}
          {lines.map((l) => (
            <div key={l.seq} className={`syslog-line lv-${l.level}`}>
              <span className="syslog-time" title={new Date(l.t * 1000).toLocaleString()}>{day(l.t)} {time(l.t)}</span>
              <span className="syslog-level">{l.level}</span>
              <span className="syslog-src">{l.logger.replace(/^proxer\./, '')}</span>
              <span className="syslog-msg">{l.msg}{l.trace ? <details><summary>traceback</summary><pre>{l.trace}</pre></details> : null}</span>
            </div>
          ))}
        </div>
        <p className="muted small">The last 2000 lines since Proxer started are kept here. The full log is in the journal of the container: <code>journalctl -u proxer</code>. Secrets are never logged.</p>
      </Card>
    </>
  )
}
