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

/** Picks a webhook from the secret store, or takes a new URL and stores it there: the URL is a credential. */
export function WebhookPicker({ kind, value, hooks, suggest, empty = '– pick –', label = 'Webhook', hint, startOpen = false, onChange, onStored }: {
  kind: 'discord' | 'webhook'; value: string; hooks: string[]; suggest: string; empty?: string; label?: string; hint?: string
  startOpen?: boolean  // show the field for a new URL right away
  onChange: (name: string) => void; onStored: () => unknown
}) {
  const [adding, setAdding] = useState(startOpen)
  const [url, setUrl] = useState('')
  const [name, setName] = useState<string | null>(null)  // null: the suggestion
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const id = useId()
  const target = name ?? freeName(kind === 'discord' ? 'discord' : 'webhook', suggest, hooks)
  const store = async () => {
    setError(null); setBusy(true)
    try {
      if (kind === 'discord') await api.saveWebhook(target, url.trim())
      else await api.createSecret({ name: target, kind: 'url', value: url.trim(), description: 'Notification webhook' })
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
          <button type="button" className="small" aria-expanded={adding} aria-controls={id} onClick={() => setAdding(!adding)}>{adding ? 'Cancel' : '+ New webhook'}</button>
        </span>
      </Field>
      {adding && <div id={id} className="stack tight">
        <ErrorBox error={error} />
        <div className="row gap">
          <Field label="Webhook URL" hint={kind === 'discord' ? 'In Discord: channel settings → Integrations → Webhooks → New webhook → Copy webhook URL' : 'The address messages are posted to, e.g. from n8n or Home Assistant'}>
            <input type="password" autoComplete="off" autoFocus value={url} placeholder={kind === 'discord' ? 'https://discord.com/api/webhooks/…' : 'https://…'} onChange={(e) => setUrl(e.target.value)} />
          </Field>
          <Field label="Name in the secret store"><input className="mono" value={target} onChange={(e) => setName(e.target.value.trim())} /></Field>
        </div>
        <div className="row gap center wrap">
          <button type="button" className="primary small" disabled={busy || !url.trim() || !target} onClick={store}>{busy ? 'Storing…' : 'Store and use'}</button>
          <span className="muted small">The URL is a credential: it goes to the secret store and never shows up in logs.</span>
        </div>
      </div>}
    </div>
  )
}
