import { useCallback, useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { fmtBytes } from '../components/LiveStatus'
import { FoldCard } from '../components/StateList'
import { Card, Empty, ErrorBox, Led, PageSkeleton } from '../components/ui'
import { plural } from '../hub'
import { useRole } from '../me'
import { area, calmText, coresText, memoryText, shares, steps, sumText } from '../sizing'
import { stampOf } from '../time'
import type { SizingMachine, SizingReport } from '../types'

const W = 180, H = 30
const CACHE = 'Proxmox counts the file cache of the VM as used memory. The VM needs less than this.'

/** The last 30 days against what the machine has: the full height is its size today. */
function Spark({ m, what }: { m: SizingMachine; what: 'cpu' | 'memory' }) {
  const values = shares(m, what)
  if (values.every((v) => v === null)) return null
  const to = what === 'cpu' ? m.suggested?.cores && m.suggested.cores / m.cores : m.suggested?.memory_mb && m.suggested.memory_mb / m.memory_mb
  return (
    <svg className="sz-spark" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
      <path d={area(values, W, H)} />
      {!!to && to < 1 && <line x1="0" x2={W} y1={H - to * H} y2={H - to * H} />}
    </svg>
  )
}

function Cpu({ m }: { m: SizingMachine }) {
  if (!m.cpu) return <span className="muted small">not known</span>
  return <><span>at most {coresText(m.cpu.high)}</span> <span className="muted small">of {m.cores}, mean {m.cpu.mean < 0.1 ? 'under 0.1' : Number(m.cpu.mean.toFixed(1))}</span><Spark m={m} what="cpu" /></>
}

function Memory({ m }: { m: SizingMachine }) {
  if (!m.memory) return <span className="muted small">not known</span>
  return <>
    <span>at most {fmtBytes(m.memory.high)}</span> <span className="muted small">of {memoryText(m.memory_mb)}{m.memory.exact ? `, mean ${fmtBytes(m.memory.mean)}` : <span title={CACHE}>, with the file cache</span>}</span>
    <Spark m={m} what="memory" />
  </>
}

const href = (m: SizingMachine) => `#/vms/${encodeURIComponent(m.name)}`

/** Do the machines have the size their work needs: what they used, and a better size to take over. */
export default function Sizing() {
  const { can } = useRole()
  const [r, setR] = useState(() => seen<SizingReport>('/api/sizing'))
  const [fresh, setFresh] = useState(false)  // never save a size from the last visit
  const [left, setLeft] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<string[]>([])
  const load = useCallback(() => api.sizing().then((x) => { setR(x); setFresh(true); setError(null) }).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { load() }, [load])
  if (!r) return error ? <><header className="page-head"><h1>Optimization</h1></header><ErrorBox error={error} /></> : <PageSkeleton title="Optimization" />

  const moves = r.machines.filter((m) => m.suggested), calm = r.machines.filter((m) => !m.suggested)
  const fits = (m: SizingMachine) => m.state === 'fits' && !m.memory_open && !m.problem && !(m.measured?.error && r.interval_min > 0)
  const fine = calm.filter(fits), open = calm.filter((m) => !fits(m)), folds = fine.length > 0 && fine.length < r.machines.length
  const mine = moves.filter((m) => can(m.name)), picked = mine.filter((m) => !left.includes(m.name))
  const take = async () => {
    setBusy(true); setError(null)
    try {
      const sizes = Object.fromEntries(picked.map((m) => [m.name, { ...(m.suggested!.cores ? { cores: m.suggested!.cores } : {}), ...(m.suggested!.memory_mb ? { memory_mb: m.suggested!.memory_mb } : {}) }]))
      setDone((await api.setSizes(sizes)).changed)
      await load()
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Optimization</h1>
          <p className="muted">What your VMs and containers used in the last {r.window_days} days, and the size that fits. Memory counts most: what one machine has, no other can use.</p>
        </div>
        {mine.length > 0 && <button className="primary" disabled={busy || !fresh || !picked.length} onClick={take}>Take over {plural(picked.length, 'suggestion')}</button>}
      </header>
      <GoodToKnow ids={['sizing']} warn />
      <ErrorBox error={error ?? r.error} />
      {done.length > 0 && <p className="status-line" role="status"><Led tone="ok" /><span>Saved for {done.join(', ')}. It counts after the next rollout, and a VM needs a restart for it.</span> <a className="text-link" href="#/rollout">Open the rollout</a></p>}
      <div className="stack">
        {moves.length > 0 && (
          <Card title="Suggestions">
            {picked.length > 0 && <p className="sz-sum">This <strong>{sumText(picked)}</strong>.</p>}
            <table className="table fold sz-table">
              <thead><tr><th>Machine</th><th>CPU</th><th>Memory</th><th>Suggestion</th></tr></thead>
              <tbody>
                {moves.map((m) => (
                  <tr key={m.name}>
                    <td className="fold-wide"><div className="row gap center">
                      {can(m.name) && <input type="checkbox" aria-label={`Take over the suggestion for ${m.name}`} checked={!left.includes(m.name)} onChange={(e) => setLeft((l) => (e.target.checked ? l.filter((n) => n !== m.name) : [...l, m.name]))} />}
                      <strong className="token"><a href={href(m)}>{m.name}</a></strong></div></td>
                    <td className="sz-use"><span className="fold-word muted">CPU </span><Cpu m={m} /></td>
                    <td className="sz-use"><span className="fold-word muted">Memory </span><Memory m={m} /></td>
                    <td className="fold-wide">
                      {steps(m).map((s) => <div key={s.what}>{s.what} {s.from} <span aria-hidden="true">→</span><span className="sr-only">to</span> <strong>{s.to}</strong>{s.more && <span className="warn-text small"> too small</span>}</div>)}
                      <div className="muted small">{m.reasons.join(' ')}{m.memory_open ? ' Whether it needs less memory is not known yet.' : ''}</div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )}
        {!folds && calm.length > 0 && (
          <Card title={moves.length ? 'No suggestion' : 'Machines'}>
            {calm.every(fits) && <p className="status-line sz-line"><Led tone="ok" />Every machine has the size it needs.</p>}
            <Calm machines={calm} report={r} />
          </Card>
        )}
        {folds && open.length > 0 && <Card title="No suggestion"><Calm machines={open} report={r} /></Card>}
        {folds && <FoldCard title="Fits" note={plural(fine.length, 'machine')}><Calm machines={fine} report={r} /></FoldCard>}
        {r.machines.length === 0 && <Card><Empty title="No VM or container yet">Once machines run on Proxmox for a week, their sizes are compared here with what they use.</Empty></Card>}
      </div>
    </>
  )
}

/** Machines without a suggestion: what they used, and why there is none. */
function Calm({ machines, report: r }: { machines: SizingMachine[]; report: SizingReport }) {
  return (
    <table className="table fold sz-table">
      <thead><tr><th>Machine</th><th>CPU</th><th>Memory</th><th>Result</th></tr></thead>
      <tbody>
        {machines.map((m) => (
          <tr key={m.name}>
            <td className="fold-wide"><strong className="token"><a href={href(m)}>{m.name}</a></strong></td>
            <td className="sz-use"><span className="fold-word muted">CPU </span><Cpu m={m} /></td>
            <td className="sz-use"><span className="fold-word muted">Memory </span><Memory m={m} /></td>
            <td className="fold-wide">
              <span className="sz-state"><Led tone={m.state === 'fits' && !m.memory_open ? 'ok' : 'none'} />{calmText(m, r.min_days)}</span>
              {(m.problem || m.reasons.length > 0) && <div className="muted small">{m.problem ?? m.reasons.join(' ')}</div>}
              {m.measured?.error && r.interval_min > 0 && <div className="warn-text small">Its memory could not be read{m.measured.at ? ` (${stampOf(m.measured.at)})` : ''}: {m.measured.error}</div>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
