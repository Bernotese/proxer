import { useId, useState } from 'react'
import { changedValues, valueText } from '../aiMode'
import { copyText } from '../copy'
import { docsUrl, type DocsPage } from '../docs'
import type { ChatCard as Card_, ChatField } from '../types'
import { Icon } from './icons'
import { ErrorBox, Led, type Tone } from './ui'

const STATE: Partial<Record<Card_['state'], [Tone, string]>> = {
  working: ['busy', 'Starting'], running: ['busy', 'Running'], done: ['ok', 'Done'], failed: ['bad', 'Did not work'], dismissed: ['off', 'Dropped'],
}

/**
 * What the model wants to change, before anything happens. Every value says whether it is from the person or from Proxer,
 * most can be changed here, and only the button does something. `act` sends one of the three answers.
 */
export function ChatCard({ card, readOnly, first, act }: {
  card: Card_; readOnly: boolean
  /** the card to settle next: its button is the filled one */
  first: boolean
  act: (what: 'confirm' | 'form' | 'dismiss', card: Card_, values: Record<string, string | number>, name: string) => Promise<unknown>
}) {
  const [typed, setTyped] = useState<Record<string, string>>({})
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const head = useId()
  const open = card.state === 'open', state = STATE[card.state]
  const go = async (what: 'confirm' | 'form' | 'dismiss') => {
    setBusy(true)
    try { await act(what, card, changedValues(card, typed), name) } finally { setBusy(false) }
  }
  const sources = card.fields.some((f) => f.editable)  // only then is there something to tell apart
  const look = first ? (card.danger ? 'danger' : 'primary') : undefined
  return (
    <section className="card chat-card" aria-labelledby={head}>
      <header className="card-head"><h2 id={head}>{card.title}</h2>{state && <span className="row gap center small"><Led tone={state[0]} /> {state[1]}</span>}</header>
      {card.fields.length > 0 && <dl className="chat-fields">
        {card.fields.map((f) => <Row key={f.key} f={f} source={sources} editable={open && f.editable && !readOnly} value={typed[f.key]} onChange={(v) => setTyped((t) => ({ ...t, [f.key]: v }))} />)}
      </dl>}
      {card.warnings.map((w) => <p key={w} className="chat-warn"><Led tone="warn" /> <span>{w}</span></p>)}
      {card.notes.map((n) => <p key={n} className="muted small">{n}</p>)}
      {card.prompt && <Prompt text={card.prompt} />}
      <ErrorBox error={card.error || null} />
      {open && readOnly && <p className="muted small">Your role can look, but not change this.</p>}
      {open && !readOnly && <>
        {card.danger && <label className="field chat-typed"><span className="field-label">Type <code>{card.machine}</code> to confirm</span>
          <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" autoCapitalize="off" spellCheck={false} /></label>}
        {card.after && <p className="muted small">Waits for “{card.after}”.</p>}
        <div className="chat-actions">
          {card.only_form
            ? <button className={look} disabled={busy || !!card.after} onClick={() => go('form')}>{busy ? 'Opening…' : card.action}</button>
            : <button className={look} disabled={busy || !!card.after || (card.danger && name !== card.machine)} onClick={() => go('confirm')}>{busy ? 'Starting…' : card.action}</button>}
          {card.form && !card.only_form && <button disabled={busy} onClick={() => go('form')}>Open in the form</button>}
          <button disabled={busy} onClick={() => go('dismiss')}>Drop</button>
        </div>
      </>}
      {(card.run || card.links.length > 0 || (!open && card.href && card.state !== 'dismissed')) && <p className="chat-links small">
        {card.run && <a href={`#/jobs/${card.run}`}>Open run</a>}
        {!open && card.href && card.state !== 'dismissed' && <a href={card.href}>{card.machine && card.kind !== 'delete' ? `Open ${card.machine}` : 'Open page'}</a>}
        {card.links.map((l) => l.doc ? <a key={l.label} href={docsUrl(l.doc as DocsPage)} target="_blank" rel="noreferrer">{l.label}</a> : <a key={l.label} href={l.href}>{l.label}</a>)}
      </p>}
    </section>
  )
}

/** The text for a large model. It leaves the network, so all of it is here to read and to change before it is copied. */
function Prompt({ text }: { text: string }) {
  const id = useId()
  const [now, setNow] = useState(text)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const copy = () => copyText(now).then(() => { setCopied(true); setError(null) }, (e) => setError((e as Error).message))
  return (
    <div className="chat-prompt">
      <label htmlFor={id} className="field-label">Prompt for Claude or Codex</label>
      <textarea id={id} rows={12} value={now} spellCheck={false} onChange={(e) => { setNow(e.target.value); setCopied(false) }} />
      <p className="muted small">It goes to another provider. Proxer left out addresses and what looks like a password. Read it, and change what you do not want to send.</p>
      <button type="button" className="primary" onClick={copy}><Icon name={copied ? 'check' : 'copy'} size={14} /> {copied ? 'Copied' : 'Copy the prompt'}</button>
      <ErrorBox error={error} />
    </div>
  )
}

/** One value: what it is now, for a change, then what it becomes, and who said so. */
function Row({ f, source, editable, value, onChange }: { f: ChatField; source: boolean; editable: boolean; value?: string; onChange: (v: string) => void }) {
  const id = useId()
  const shown = value ?? String(f.value ?? '')
  const mine = f.by === 'you' || (value !== undefined && value !== String(f.value ?? ''))
  return <>
    <dt>{editable ? <label htmlFor={id}>{f.label}</label> : f.label}</dt>
    <dd>
      {f.was !== null && <span className="muted">{valueText(f, f.was)} <span aria-label="becomes">→</span></span>}
      {!editable ? <span className="chat-value">{valueText(f)}</span> : f.kind === 'choice'
        ? <select id={id} value={shown} onChange={(e) => onChange(e.target.value)}>{f.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>
        : <input id={id} className={f.kind === 'number' ? 'chat-number' : undefined} inputMode={f.kind === 'number' ? 'decimal' : undefined} value={shown} autoComplete="off" autoCapitalize="off" spellCheck={false} onChange={(e) => onChange(e.target.value)} />}
      {editable && f.unit && <span className="muted">{f.unit}</span>}
      {source && <span className={mine ? 'chat-by you' : 'chat-by'}>{mine ? 'from you' : 'from Proxer'}</span>}
    </dd>
  </>
}
