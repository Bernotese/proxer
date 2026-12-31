import { useEffect, useState } from 'react'
import { api } from '../api'
import type { DailySummary, NotifyChannel, SummaryFact, SummaryReport } from '../types'
import { stampOf } from '../time'
import { Card, ErrorBox, Field, FormArea, Led } from './ui'

const OFF: DailySummary = { enabled: false, time: '07:30', language: 'en', only_problems: false }
const TONE: Record<SummaryFact['level'], 'bad' | 'warn' | 'none'> = { bad: 'bad', soon: 'warn', info: 'none' }
const WORD: Record<SummaryFact['level'], string> = { bad: 'urgent', soon: 'soon', info: 'good to know' }

/** The message once a day: when, in which language, to which channels, and what it would say now. */
export function SummaryCard({ conf = OFF, channels, admin, dirty, epoch, preview, onChange, onChannels }: {
  conf?: DailySummary; channels: NotifyChannel[]; admin: boolean; dirty: boolean; epoch: number
  preview: boolean  // whether the account may see it: it is about every machine
  onChange: (c: DailySummary) => void; onChannels: (c: NotifyChannel[]) => void
}) {
  const [report, setReport] = useState<SummaryReport | null>(null)
  const [busy, setBusy] = useState<'show' | 'send' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  useEffect(() => { setSaid(null) }, [conf.language, epoch])
  const told = channels.filter((c) => c.events.includes('summary'))
  const toggle = (name: string, on: boolean) => onChannels(channels.map((c) => c.name !== name ? c : { ...c, events: on ? [...c.events, 'summary'] : c.events.filter((e) => e !== 'summary') }))
  const show = async () => {
    setBusy('show'); setError(null); setSaid(null)
    try { setReport(await api.summary(conf.language)) } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  const send = async () => {
    setBusy('send'); setError(null); setSaid(null)
    try { setSaid(`On its way to ${(await api.sendSummary()).channels.join(', ')}`) } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  return (
    <Card id="s-summary" title="Daily summary">
      <FormArea readOnly={!admin}><div className="form">
        <label className="check"><input type="checkbox" checked={conf.enabled} onChange={(e) => onChange({ ...conf, enabled: e.target.checked })} /> Once a day, tell me what is urgent, what comes up soon and what is news</label>
        {conf.enabled && <>
          <div className="row gap">
            <Field label="Time" hint="Local time of the Proxer container"><input type="time" required value={conf.time} onChange={(e) => e.target.value && onChange({ ...conf, time: e.target.value.slice(0, 5) })} /></Field>
            <Field label="Language"><select value={conf.language} onChange={(e) => onChange({ ...conf, language: e.target.value as DailySummary['language'] })}><option value="en">English</option><option value="de">Deutsch</option></select></Field>
          </div>
          <label className="check"><input type="checkbox" checked={conf.only_problems} onChange={(e) => onChange({ ...conf, only_problems: e.target.checked })} /> Only when something needs me</label>
          {channels.length > 0 && <div role="group" aria-label="Channels of the daily summary">
            <span className="field-label">Send it to</span>
            {channels.map((c, i) => <label key={i} className="check"><input type="checkbox" checked={c.events.includes('summary')} onChange={(e) => toggle(c.name, e.target.checked)} /> {c.name || '(no name)'}</label>)}
          </div>}
          {told.length === 0 && <p className="warn-text small">{channels.length ? 'Choose a channel, otherwise nothing is sent.' : 'Add a channel above first, otherwise nothing is sent.'}</p>}
        </>}
      </div></FormArea>
      <ErrorBox error={error} />
      {preview && <div className="row gap center wrap" style={{ marginTop: 12 }}>
        <button type="button" disabled={busy !== null} onClick={show}>{busy === 'show' ? 'Looking…' : 'Show it now'}</button>
        {admin && <button type="button" disabled={busy !== null || dirty || told.length === 0} title={dirty ? 'Save first' : undefined} onClick={send}>{busy === 'send' ? 'Sending…' : 'Send now'}</button>}
        {said && <span role="status" className="ok-text small">{said}</span>}
      </div>}
      {report && <section aria-label="What it says now" className="stack tight" style={{ marginTop: 12 }}>
        <strong>{report.title}</strong>
        {report.facts.length === 0 && <span className="muted">Nothing to report.</span>}
        <ul className="stack tight" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {report.facts.map((f, i) => <li key={i} className="row gap center"><Led tone={TONE[f.level]} label={WORD[f.level]} /><a href={f.href}>{f.text}</a></li>)}
        </ul>
        {report.last && <span className="muted small">Last sent {stampOf(report.last.at)}{report.last.channels.length ? ` to ${report.last.channels.join(', ')}` : ', but no channel has it'}</span>}
      </section>}
    </Card>
  )
}
