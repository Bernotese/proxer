import { useCallback, useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import EnergyChart from '../components/EnergyChart'
import GoodToKnow from '../components/GoodToKnow'
import { Card, Empty, ErrorBox, Led, PageSkeleton } from '../components/ui'
import { EnergyViews } from '../components/Views'
import { byUse, costText, kwhText, measuredHref, SPANS, wattText } from '../energy'
import { plural } from '../hub'
import { useRole } from '../me'
import { go } from '../router'
import { stampOf } from '../time'
import type { EnergyHistory, EnergyMeter, EnergyPeriod, EnergyReport, EnergySpan, EnergySum } from '../types'

const LIVE_MS = 10_000, HISTORY_MS = 5 * 60_000
const PERIODS: [id: EnergyPeriod, label: string][] = [['today', 'Today'], ['month', 'This month'], ['year', 'This year']]

/** Asks `load` now and every `ms` while the page is looked at. */
function useEvery(load: () => Promise<void>, ms: number) {
  useEffect(() => {
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, ms)
    return () => window.clearInterval(timer)
  }, [load, ms])
}

/** Without a plug there is nothing to show: the next step. Also the page of the plugs while no Home Assistant is connected. */
export function NoSource({ connected }: { connected: boolean }) {
  const { canWrite } = useRole()
  return connected ? (
    <Card><Empty title="No plug is assigned yet" action={canWrite ? <button className="primary" onClick={() => go('/energy/devices')}>Assign the plugs</button> : undefined}>
      Home Assistant is connected. Say which plug measures which of your devices, and what a kilowatt hour costs.
    </Empty></Card>
  ) : (
    <Card><Empty title="Home Assistant is not connected" action={canWrite ? <button className="primary" onClick={() => go('/integrations/new/homeassistant')}>Connect Home Assistant</button> : undefined}>
      Smart plugs in Home Assistant measure what your servers use. Proxer reads them and shows the power, the energy and the cost. It never switches a plug.
    </Empty></Card>
  )
}

/** One sum: the cost when there is a price, and the energy. A sum that is not known says so. */
function Sum({ s, currency, big }: { s: EnergySum; currency: string; big?: boolean }) {
  if (s.kwh === null) return <span className="muted small">not measured</span>
  const [first, second] = s.cost === null ? [kwhText(s.kwh), null] : [costText(s.cost, currency), kwhText(s.kwh)]
  return big ? <><strong className="en-value">{first}</strong>{second && <span className="muted small">{second}</span>}</>
    : <><span>{first}</span>{second && <span className="muted small en-second">{second}</span>}</>
}

/** What a sum leaves out: hours without a value, and the time before there was a plug. */
const short = (m: EnergyMeter, p: EnergyPeriod) => [
  m[p].since !== null && `since ${stampOf(m[p].since)}`, m[p].missing > 0 && `${plural(m[p].missing, 'hour')} missing`,
].filter(Boolean).join(', ')

function Devices({ r }: { r: EnergyReport }) {
  return (
    <Card title="By device">
      <table className="table fold en-table">
        <thead><tr><th>Device</th><th className="en-num">Now</th>{PERIODS.map(([p, label]) => <th key={p} className="en-num">{label}</th>)}</tr></thead>
        <tbody>
          {byUse(r.meters).map((m) => {
            const href = measuredHref(m.measures), bad = m.problem && !r.connections.find((c) => c.id === m.connection)?.error
            return (
              <tr key={m.id}>
                <td className="fold-wide">
                  <strong className="token">{href ? <a href={href}>{m.name}</a> : m.name}</strong>
                  {m.calculated && m.year.kwh !== null && <div className="muted small">kWh calculated from the power</div>}
                  {m.measures.gone && <div className="warn-text small">What it measured is not in Proxer any more.</div>}
                  {bad && <div className="warn-text small">Power: {m.problem}</div>}
                  {m.history_problem && <div className="warn-text small">History: {m.history_problem}</div>}
                </td>
                <td className="en-num"><span className="fold-word muted">Now </span>{m.watts === null ? <span className="muted small">not known</span> : wattText(m.watts)}</td>
                {PERIODS.map(([p, label]) => (
                  <td key={p} className="en-num"><span className="fold-word muted">{label} </span><Sum s={m[p]} currency={r.currency} />
                    {short(m, p) && <div className="muted small">{short(m, p)}</div>}</td>
                ))}
              </tr>
            )
          })}
        </tbody>
      </table>
    </Card>
  )
}

function History({ r }: { r: EnergyReport }) {
  const [span, setSpan] = useState<EnergySpan>('day')
  const [only, setOnly] = useState('')
  const [got, setGot] = useState<EnergyHistory | null>(() => seen('/api/energy/history?period=day'))
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => api.energyHistory(span).then((h) => { setGot(h); setError(null) }).catch((e) => setError((e as Error).message)), [span])
  useEvery(load, HISTORY_MS)
  const data = got?.period === span ? got : seen<EnergyHistory>(`/api/energy/history?period=${span}`)
  const chosen = r.meters.filter((m) => m.id === only), meters = chosen.length ? chosen : r.meters
  const { title } = SPANS.find((s) => s.id === span)!
  return (
    <Card title={title} actions={<>
      {r.meters.length > 1 && <select className="en-device" aria-label="Device" value={chosen.length ? only : ''} onChange={(e) => setOnly(e.target.value)}>
        <option value="">All devices</option>{r.meters.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
      </select>}
      <div className="segmented" role="group" aria-label="Period">
        {SPANS.map((s) => <button key={s.id} type="button" className={s.id === span ? 'active' : undefined} aria-pressed={s.id === span} onClick={() => setSpan(s.id)}>{s.label}</button>)}
      </div>
    </>}>
      <ErrorBox error={error} />
      {data ? data.bars.length > 0 ? <EnergyChart key={span} span={span} bars={data.bars} meters={meters} price={r.price} currency={r.currency} />
        : <p className="muted">The history could not be read.</p>
        : !error && <><p className="sr-only" role="status">Loading…</p><span className="skel en-wait" aria-hidden="true" /></>}
    </Card>
  )
}

/** What the devices behind smart plugs use now, what they used, and what it costs. */
export default function Energy() {
  const { canWrite } = useRole()
  const [r, setR] = useState(() => seen<EnergyReport>('/api/energy'))
  const [connected, setConnected] = useState<boolean | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => api.energy().then((x) => { setR(x); setError(null) }).catch((e) => setError((e as Error).message)), [])
  useEvery(load, LIVE_MS)
  const none = !!r && !r.meters.length && !r.error
  useEffect(() => {
    if (none) api.integrations().then((x) => setConnected(x.integrations.some((i) => i.capabilities.includes('energy')))).catch((e) => setError((e as Error).message))
  }, [none])
  if (!r || (none && connected === null)) return error ? <><header className="page-head"><h1>Energy</h1></header><ErrorBox error={error} /></> : <PageSkeleton title="Energy" />
  const n = r.meters.length, t = r.total
  const some = (measured: number) => measured > 0 && measured < n && <span className="muted small">{measured} of {n} devices</span>
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Energy</h1>
          <p className="muted">What is behind your smart plugs, not the whole home.{r.price !== null && ` ${costText(r.price, r.currency)} per kWh, for the past as well.`}</p>
        </div>
        {(n > 0 || connected || r.error) && <EnergyViews at="energy" />}
      </header>
      <GoodToKnow ids={['energy']} />
      <ErrorBox error={error ?? r.error} />
      {r.connections.filter((c) => c.error || c.history_error).map((c) => (
        <div key={c.id} className="needs-module" role="alert"><Led tone="bad" />
          <span className="grow"><strong>{c.name}</strong>: {c.error ?? c.history_error}{(c.error || c.history_error) && t.year.kwh !== null && '. The sums are from before.'}</span>
          <a className="small accent" href={`#/integrations/${encodeURIComponent(c.id)}`}>Open the connection</a></div>
      ))}
      {none ? <NoSource connected={!!connected} /> : n > 0 && (
        <div className="stack">
          <section className="card en-sums" aria-label="Sums">
            <div><span className="muted">Now</span>{t.watts === null ? <span className="muted small">not known</span> : <strong className="en-value">{wattText(t.watts)}</strong>}{some(t.measured)}</div>
            {PERIODS.map(([p, label]) => <div key={p}><span className="muted">{label}</span><Sum big s={t[p]} currency={r.currency} />{some(t[p].measured)}</div>)}
          </section>
          {r.price === null && canWrite && <p className="status-line en-line"><Led tone="none" />Costs appear once there is a price. <a className="text-link" href="#/energy/devices">Set the price</a></p>}
          <History r={r} />
          <Devices r={r} />
        </div>
      )}
    </>
  )
}
