import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { appHref } from '../apps'
import { plural } from '../hub'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { loadOpenChanges, useOpenChanges } from '../openChanges'
import { checksFor, firstPick, isEmpty, partsOf, runsFor, type PartRun, type Picked } from '../pages/rolloutParts'
import { go } from '../router'
import { useStates } from '../states'
import type { AppOut, Change } from '../types'
import DocsLink from './DocsLink'
import { Icon } from './icons'
import { Badge, Card, ErrorBox, Led } from './ui'

/** Starts them in this order; each waits for the ones before it that work on the same machine. */
export async function startAll(runs: PartRun[]) {
  let first = ''
  let n = 0
  try {
    for (const r of runs) {
      const job = await api.startJob(r.action, r.target, r.options)
      first ||= job.id
      n++
    }
  } catch (e) {
    throw n ? new Error(`${n} of ${runs.length} runs were started, then: ${(e as Error).message}`) : e
  }
  go(runs.length === 1 ? `/jobs/${first}` : '/runs')
}

/** On top of the rollout of all machines: what is open, by where it comes from, to pick, check and roll out. */
export default function RolloutParts({ changes }: { changes: Change[] }) {
  const open = useOpenChanges()
  const states = useStates()
  const { can } = useRole()
  const [apps, setApps] = useState<AppOut[] | null>(null)
  const [mine, setMine] = useState<Picked | null>(null)  // null: nobody has ticked anything yet
  const [starting, setStarting] = useState<'roll' | 'check' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const launching = useRef(false)
  useEffect(() => {
    void loadOpenChanges()
    api.apps().then((r) => setApps(r.apps)).catch(() => setApps([]))
  }, [])
  const parts = useMemo(() => partsOf(open, states, apps ?? [], changes), [open, states, apps, changes])
  if (!open || !states || !apps) return null

  const start = firstPick(parts)
  const allowed: Picked = {
    baseline: new Set([...start.baseline].filter((n) => can(n))), machines: new Set([...start.machines].filter((n) => can(n))),
    apps: new Set(parts.apps.filter((a) => start.apps.has(a.id) && can(a.machine)).map((a) => a.id)),
  }
  const picked = mine ?? allowed
  const pick = (kind: keyof Picked, names: string[], on: boolean) => {
    const next: Picked = { baseline: new Set(picked.baseline), machines: new Set(picked.machines), apps: new Set(picked.apps) }
    for (const n of names) { if (on) next[kind].add(n); else next[kind].delete(n) }
    // an app needs its machine: it comes with the app, and the app goes with it
    for (const a of parts.apps) {
      if (!a.needs) continue
      if (kind === 'apps' && on && names.includes(a.id)) next.machines.add(a.needs)
      if (kind === 'machines' && !on && names.includes(a.needs)) next.apps.delete(a.id)
    }
    setMine(next)
  }
  const runs = runsFor(parts, picked)
  const checks = checksFor(parts, picked)
  const b = parts.baseline
  const reach = b.machines.filter((n) => can(n))
  const nothing = !b.outdated.length && !parts.apps.length && !parts.machines.length
  // nothing of the spec is open, so what the plan still wants to change was changed on Proxmox itself
  const differs = [...new Set(changes.filter((c) => !['unmanaged', 'error', 'replace', 'destroy'].includes(c.kind)).map((c) => c.vm))]
  const mayAny = reach.length > 0 || parts.machines.some((m) => can(m.name)) || parts.apps.some((a) => can(a.machine))

  const launch = async (which: 'roll' | 'check') => {
    if (launching.current) return
    launching.current = true
    setStarting(which); setError(null)
    try { await startAll(which === 'roll' ? runs : checks) }
    catch (e) { setError((e as Error).message); launching.current = false; setStarting(null) }
  }

  return (
    <Card title="What to roll out" className="rp">
      {nothing && <p className="row gap center"><Led tone="ok" /> Everything saved is rolled out.</p>}
      {nothing && differs.length > 0 && <p className="rp-differs"><Led tone="drift" /><span>On Proxmox {differs.length > 4 ? plural(differs.length, 'machine') : differs.join(', ')} {differs.length === 1 ? 'differs' : 'differ'} from what is saved. A rollout sets {differs.length === 1 ? 'it' : 'them'} back. <a className="text-link" href="#/rollout/~drift">Compare</a></span></p>}

      {b.machines.length > 0 && (
        <section className="rp-group" aria-labelledby="rp-baseline">
          <h3 id="rp-baseline"><Icon name="shield" size={14} /> Baseline
            <span className="muted small">{b.outdated.length ? `outdated on ${b.outdated.length} of ${plural(b.machines.length, 'machine')}` : `up to date on ${plural(b.machines.length, 'machine')}`}</span>
            <a className="small" href="#/modules/~baseline">Edit</a>
          </h3>
          {b.what.length > 0 && <p className="small">{b.what.join(', ')}</p>}
          <div className="chips" role="group" aria-label="Machines to roll the baseline out to">
            {b.machines.map((n) => {
              const on = picked.baseline.has(n)
              return (
                <button key={n} type="button" className={on ? 'pill active' : 'pill'} aria-pressed={on} disabled={!can(n)} onClick={() => pick('baseline', [n], !on)}>
                  {on && <Icon name="check" size={12} />} {n}{b.outdated.includes(n) && <span className="warn-text"> outdated</span>}
                </button>
              )
            })}
            {reach.length > 1 && (
              <button type="button" className="link small" onClick={() => pick('baseline', reach, !reach.every((n) => picked.baseline.has(n)))}>
                {reach.every((n) => picked.baseline.has(n)) ? 'None' : 'All'}
              </button>
            )}
          </div>
        </section>
      )}

      {parts.apps.length > 0 && (
        <section className="rp-group" aria-labelledby="rp-apps">
          <h3 id="rp-apps"><Icon name="grid" size={14} /> Apps</h3>
          <ul>
            {parts.apps.map((a) => (
              <li key={a.id}>
                <label className="check">
                  <input type="checkbox" checked={picked.apps.has(a.id)} disabled={!!a.why || !can(a.machine)} onChange={(e) => pick('apps', [a.id], e.target.checked)} />
                  <span><strong>{a.name}</strong> <span className="muted small">on {a.machine}</span></span>
                </label>
                <span className={`small rp-text${a.bad || a.why ? ' bad' : ''}`}>{a.why || a.text}</span>
                <a className="small" href={appHref(a.id)}>Open</a>
              </li>
            ))}
          </ul>
        </section>
      )}

      {parts.machines.length > 0 && (
        <section className="rp-group" aria-labelledby="rp-machines">
          <h3 id="rp-machines"><Icon name="server" size={14} /> Machines</h3>
          <ul>
            {parts.machines.map((m) => (
              <li key={m.name}>
                <label className="check">
                  <input type="checkbox" checked={picked.machines.has(m.name)} disabled={!!m.why || !can(m.name)} onChange={(e) => pick('machines', [m.name], e.target.checked)} />
                  <span><strong className="mono">{m.name}</strong>{m.kind === 'new' && <> <Badge tone="busy">new</Badge></>}{m.kind === 'removed' && <> <Badge tone="bad">removed</Badge></>}</span>
                </label>
                <span className={`small rp-text${m.bad ? ' bad' : ''}`}>{m.text}{m.why && <span className="warn-text"> ({m.why})</span>}</span>
                {m.kind !== 'removed' && <a className="small" href={m.why ? `#/rollout/${encodeURIComponent(m.name)}` : machineHref(m.name, m.type === 'host' ? 'host' : 'vm')}>{m.why ? 'Review' : 'Open'}</a>}
              </li>
            ))}
          </ul>
        </section>
      )}

      {mayAny && (
        <div className="ro-go">
          <span className="muted small" role="status">
            {isEmpty(picked) ? 'Nothing is selected.' : runs.length > 1 ? `${runs.length} runs, one after the other where they meet.` : 'One run.'} <DocsLink to="rollout" />
          </span>
          <span className="row gap wrap">
            <button disabled={!checks.length || !!starting} title={checks.length ? 'Says what the modules would change. Changes nothing.' : 'Nothing selected can be compared yet. What happens on Proxmox is in the plan below.'} onClick={() => void launch('check')}>
              <Icon name="eye" /> {starting === 'check' ? 'Starting…' : 'Check selection'}</button>
            <button className="primary" disabled={!runs.length || !!starting} onClick={() => void launch('roll')}><Icon name="play" /> {starting === 'roll' ? 'Starting…' : 'Roll out selection'}</button>
          </span>
        </div>
      )}
      <ErrorBox error={error} />
    </Card>
  )
}

/** The way from a change of the baseline to the machines, where the baseline is edited. */
export function RollOutBaseline() {
  const open = useOpenChanges()
  const { can } = useRole()
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const machines = (open?.baseline?.outdated ?? []).filter((n) => can(n))
  if (!machines.length) return null
  const start = async () => {
    setStarting(true); setError(null)
    try { await startAll([{ action: 'configure', target: null, options: { part: 'baseline', machines } }]) }
    catch (e) { setError((e as Error).message); setStarting(false) }
  }
  return (
    <div className="baseline-row">
      <p className="status-line grow"><Led tone="warn" /><span>Not rolled out on {machines.length > 4 ? plural(machines.length, 'machine') : machines.join(', ')}.</span></p>
      <a className="small" href="#/rollout">Select</a>
      <button className="small primary" disabled={starting} title="Sets up only the baseline there, not the machines' own modules" onClick={() => void start()}>
        <Icon name="play" size={14} /> {starting ? 'Starting…' : `Roll out to ${plural(machines.length, 'machine')}`}</button>
      <ErrorBox error={error} />
    </div>
  )
}
