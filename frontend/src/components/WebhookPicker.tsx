import { useId, useState } from 'react'
import { api } from '../api'
import { ErrorBox, Field } from './ui'

/** A name in the secret store that is still free: discord/ops, discord/ops-2, ... */
export function freeName(folder: string, name: string, taken: string[]) {
  const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'webhook'
  let out = `${folder}/${slug}`
  for (let n = 2; taken.includes(out); n++) out = `${folder}/${slug}-${n}`
  return out
}

const NEW = {
  discord: { folder: 'discord', what: 'webhook', label: 'Webhook URL', placeholder: 'https://discord.com/api/webhooks/…', hint: 'In Discord: channel settings → Integrations → Webhooks → New webhook → Copy webhook URL', note: 'The URL' },
  webhook: { folder: 'webhook', what: 'webhook', label: 'Webhook URL', placeholder: 'https://…', hint: 'The address messages are posted to, e.g. from n8n or Home Assistant', note: 'The URL' },
  telegram: { folder: 'telegram', what: 'token', label: 'Token of the bot', placeholder: '123456789:AA…', hint: 'In Telegram: write to @BotFather, send /newbot, copy the token', note: 'The token' },
}

/** Picks a webhook (or the token of a bot) from the secret store, or takes a new one and stores it there: it is a credential. */
export function WebhookPicker({ kind, value, hooks, suggest, empty = '– pick –', label = 'Webhook', hint, startOpen = false, onChange, onStored }: {
  kind: 'discord' | 'webhook' | 'telegram'; value: string; hooks: string[]; suggest: string; empty?: string; label?: string; hint?: string
  startOpen?: boolean  // show the field for a new URL right away
  onChange: (name: string) => void; onStored: () => unknown
}) {
  const [adding, setAdding] = useState(startOpen)
  const [url, setUrl] = useState('')
  const [name, setName] = useState<string | null>(null)  // null: the suggestion
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const id = useId()
  const { folder, what, ...text } = NEW[kind]
  const target = name ?? freeName(folder, suggest, hooks)
  const store = async () => {
    setError(null); setBusy(true)
    try {
      if (kind === 'discord') await api.saveWebhook(target, url.trim())
      else await api.createSecret({ name: target, kind: kind === 'telegram' ? 'token' : 'url', value: url.trim(), description: kind === 'telegram' ? 'Telegram bot' : 'Notification webhook' })
      setAdding(false); setUrl(''); setName(null)
      onChange(target)
      await onStored()
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="stack tight">
      <Field label={label} hint={hint}>
        <span className="row gap center">
          <select className="grow" value={value} onChange={(e) => onChange(e.target.value)}>
            <option value="">{empty}</option>
            {[...new Set([...hooks, ...(value ? [value] : [])])].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
          <button type="button" className="small" aria-expanded={adding} aria-controls={id} onClick={() => setAdding(!adding)}>{adding ? 'Cancel' : `+ New ${what}`}</button>
        </span>
      </Field>
      {adding && <div id={id} className="stack tight">
        <ErrorBox error={error} />
        <div className="row gap">
          <Field label={text.label} hint={text.hint}>
            <input type="password" autoComplete="off" autoFocus value={url} placeholder={text.placeholder} onChange={(e) => setUrl(e.target.value)} />
          </Field>
          <Field label="Name in the secret store"><input className="mono" value={target} onChange={(e) => setName(e.target.value.trim())} /></Field>
        </div>
        <div className="row gap center wrap">
          <button type="button" className="primary small" disabled={busy || !url.trim() || !target} onClick={store}>{busy ? 'Storing…' : 'Store and use'}</button>
          <span className="muted small">{text.note} is a credential: it goes to the secret store and never shows up in logs.</span>
        </div>
      </div>}
    </div>
  )
}
