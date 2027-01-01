import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Icon } from './icons'
import { CHANNEL_LOOK, IconTile } from './looks'
import { SecretRefButton } from './SecretRef'
import { Card, Empty, Field, FormArea, Led, ListInput } from './ui'
import { WebhookPicker } from './WebhookPicker'
import type { ChannelStatus, ChannelTLS, JobDef, NotifyChannel, NotifyEventInfo, TelegramChat } from '../types'
import { stampOf } from '../time'

const TYPE_LABEL: Record<NotifyChannel['type'], string> = { discord: 'Discord', telegram: 'Telegram', ntfy: 'ntfy', smtp: 'E-mail', webhook: 'Webhook' }
const TLS: ChannelTLS = { verify: true, ca: null }

function fresh(type: NotifyChannel['type'], name: string, events: string[]): NotifyChannel {
  if (type === 'discord') return { type, name, events, secret: '', mention: null }
  if (type === 'telegram') return { type, name, events, secret: '', chat_id: '' }
  if (type === 'webhook') return { type, name, events, secret: '', token_secret: null, token_header: 'Authorization', tls: TLS }
  if (type === 'ntfy') return { type, name, events, url: 'https://ntfy.sh', topic: '', topic_secret: null, secret: null, tls: TLS }
  return { type, name, events, host: '', port: 587, security: 'starttls', username: null, secret: null, sender: '', to: [], tls: TLS }
}

const where = (c: NotifyChannel) => c.type === 'discord' || c.type === 'webhook' ? c.secret : c.type === 'telegram' ? c.chat_id && `chat ${c.chat_id}` : c.type === 'ntfy' ? `${c.url}/${c.topic || '•••'}` : c.host && `${c.to.join(', ')} via ${c.host}`

/** Global notification channels: part of the settings, saved with the page's "Save & commit". */
export function NotificationsCard({ channels, hooks, jobs, publicUrl, admin, onChange, onHook }: {
  channels: NotifyChannel[]; hooks: string[]; jobs?: JobDef[] | null; publicUrl?: string | null; admin: boolean; onChange: (c: NotifyChannel[]) => void
  onHook: () => unknown  // a webhook was stored: load the names again
}) {
  const [open, setOpen] = useState<number | null>(null)
  const [events, setEvents] = useState<NotifyEventInfo[]>([])
  const [status, setStatus] = useState<Record<string, ChannelStatus>>({})
  const [tests, setTests] = useState<Record<number, 'running' | { ok: boolean; message: string }>>({})
  useEffect(() => { 
    if (!admin) return
    api.notificationStatus().then(setStatus).catch(() => {})
    api.notificationEvents().then(setEvents).catch(() => {})
  }, [admin])

  const put = (i: number, c: NotifyChannel) => { setTests((t) => { const n = { ...t }; delete n[i]; return n }); onChange(channels.map((x, n) => (n === i ? c : x))) }
  const add = (type: NotifyChannel['type']) => {
    let name: string = type === 'smtp' ? 'mail' : type
    for (let n = 2; channels.some((c) => c.name.toLowerCase() === name); n++) name = `${type === 'smtp' ? 'mail' : type}-${n}`
    onChange([...channels, fresh(type, name, events.filter((e) => e.default).map((e) => e.id))])
    setOpen(channels.length)
  }
  const remove = (i: number) => { setOpen(null); setTests({}); onChange(channels.filter((_, n) => n !== i)) }
  const test = async (i: number) => {
    setTests((t) => ({ ...t, [i]: 'running' }))
    let result
    try { await api.testNotification(channels[i]); result = { ok: true, message: 'Test message sent' } } catch (e) { result = { ok: false, message: (e as Error).message } }
    setTests((t) => ({ ...t, [i]: result }))
  }

  return (
    <Card id="s-channels" title="Channels">
      <p className="muted small">Changes count after <strong>Save &amp; commit</strong>.</p>
      {channels.length === 0 && <Empty title="No channel yet">Nothing is sent. A Discord channel needs only its webhook URL.</Empty>}
      {channels.length > 0 && !publicUrl && <p className="warn-text small">Set the <a href="#/settings/proxer">Public URL</a> to get links in the messages.</p>}
      {channels.map((c, i) => {
        const t = tests[i], last = status[c.name]
        const by = jobs?.filter((j) => j.notify.channels.some((x) => x.channel === c.name)).map((j) => j.name || j.id)
        return (
          <div key={i}>
            <div className="list-row channel-row">
              <span className="row gap center wrap">
                {last && <span title={`Last message ${stampOf(last.at)}${last.error ? `: ${last.error}` : ''}`}><Led tone={last.ok ? 'ok' : 'bad'} label={last.ok ? 'last message sent' : 'last message failed'} /></span>}
                <IconTile look={CHANNEL_LOOK[c.type]} size={14} /><strong>{c.name || '(no name)'}</strong><span className="chip tag">{TYPE_LABEL[c.type]}</span>
                <span className="muted small break">{where(c)}</span>
                <span className="muted small">{c.events.length === events.length ? 'all events' : c.events.length === 0 ? (by?.length ? 'nothing but' : 'no events') : `${c.events.length} event${c.events.length === 1 ? '' : 's'}`}{by && by.length > 0 && ` ${c.events.length === 0 ? '' : '+ '}the job${by.length === 1 ? '' : 's'} ${by.join(', ')}`}</span>
                {by?.length === 0 && c.events.length === 0 && <span className="warn-text small">and no job names it: nothing is sent there</span>}
              </span>
              {admin && <span className="row gap">
                <button disabled={t === 'running'} onClick={() => test(i)}>{t === 'running' ? 'Sending…' : 'Send test'}</button>
                <button aria-expanded={open === i} onClick={() => setOpen(open === i ? null : i)}><Icon name="edit" size={14} />{open === i ? 'Close' : 'Edit'}</button>
                <button className="danger" onClick={() => remove(i)}>Remove</button>
              </span>}
            </div>
            {t && t !== 'running' && <p role="status" className={t.ok ? 'ok-text small' : 'bad-text small'}>{t.message}</p>}
            {last?.error && !t && <p className="bad-text small">Last message failed: {last.error}</p>}
            {open === i && <FormArea readOnly={!admin}><ChannelForm channel={c} hooks={hooks} events={events} onHook={onHook} onChange={(n) => put(i, n)} /></FormArea>}
          </div>
        )
      })}
      {Object.entries(status).filter(([name, l]) => name.startsWith('(Discord of ') && l.error).map(([name, l]) => (
        <p key={name} className="bad-text small">Last message to the old webhook {name} failed: {l.error}</p>
      ))}
      {admin && <div className="row gap center wrap" style={{ marginTop: 12 }}>
        <span className="muted small">Add a channel:</span>
        {(['discord', 'telegram', 'ntfy', 'smtp', 'webhook'] as const).map((t) => <button key={t} disabled={events.length === 0} onClick={() => add(t)}>+ {TYPE_LABEL[t]}</button>)}
      </div>}
    </Card>
  )
}

function ChannelForm({ channel: c, hooks, events, onHook, onChange }: { channel: NotifyChannel; hooks: string[]; events: NotifyEventInfo[]; onHook: () => unknown; onChange: (c: NotifyChannel) => void }) {
  const toggle = (id: string, on: boolean) => onChange({ ...c, events: events.map((e) => e.id).filter((x) => (x === id ? on : c.events.includes(x))) })
  return (
    <div className="form channel-form">
      <Field label="Name"><input value={c.name} maxLength={40} onChange={(e) => onChange({ ...c, name: e.target.value })} /></Field>
      {c.type === 'discord' && (
        <div className="stack tight">
          <WebhookPicker kind="discord" startOpen={!c.secret} value={c.secret} hooks={hooks} suggest={c.name} onStored={onHook} onChange={(secret) => onChange({ ...c, secret })} />
          <Field label="Mention (optional)" hint="@here, @everyone, <@user id> or <@&role id>"><input value={c.mention ?? ''} placeholder="nobody" onChange={(e) => onChange({ ...c, mention: e.target.value || null })} /></Field>
        </div>
      )}
      {c.type === 'telegram' && <TelegramFields channel={c} onChange={onChange} />}
      {c.type === 'webhook' && <>
        <WebhookPicker kind="webhook" startOpen={!c.secret} value={c.secret} hooks={hooks} suggest={c.name} onStored={onHook} onChange={(secret) => onChange({ ...c, secret })} hint="Every message is posted there as JSON, e.g. to n8n, Home Assistant or your own script." />
        <div className="row gap">
          <SecretField label="Token (optional)" hint="Name of the entry with a token the receiver checks." value={c.token_secret ?? ''} placeholder="webhook/token" onChange={(v) => onChange({ ...c, token_secret: v || null })} />
          {c.token_secret && <Field label="Header" hint="Authorization sends “Bearer <token>”, any other header the token alone."><input className="mono" value={c.token_header} onChange={(e) => onChange({ ...c, token_header: e.target.value.trim() })} /></Field>}
        </div>
        <TlsFields tls={c.tls} onChange={(tls) => onChange({ ...c, tls })} />
      </>}
      {c.type === 'ntfy' && <>
        <div className="row gap">
          <Field label="Server" hint="Root URL without the topic. Your own server may be a private address."><input className="mono" value={c.url} onChange={(e) => onChange({ ...c, url: e.target.value.trim() })} /></Field>
          {c.topic_secret === null
            ? <Field label="Topic" hint="Up to 64 letters, digits, - and _. Stored in git."><input className="mono" value={c.topic ?? ''} onChange={(e) => onChange({ ...c, topic: e.target.value.trim() })} /></Field>
            : <SecretField label="Secret with the topic" hint="The value of this entry is the topic." value={c.topic_secret} placeholder="ntfy/topic" onChange={(v) => onChange({ ...c, topic_secret: v })} />}
        </div>
        <label className="check"><input type="checkbox" checked={c.topic_secret !== null} onChange={(e) => onChange({ ...c, topic: e.target.checked ? null : '', topic_secret: e.target.checked ? '' : null })} /> Keep the topic in the secret store</label>
        {c.topic_secret === null && !c.secret && <p className="warn-text small">Anyone who knows the topic can read the messages and send their own, unless the server has access control: keep it in the secret store.</p>}
        <SecretField label="Access token (optional)" hint="Name of the entry with a token (tk_…)." value={c.secret ?? ''} placeholder="ntfy/token" onChange={(v) => onChange({ ...c, secret: v || null })} />
        {c.secret && c.url.toLowerCase().startsWith('http://') && <p className="warn-text small">Plain http: the token crosses the network unencrypted.</p>}
        {c.url.toLowerCase().startsWith('https://') && <TlsFields tls={c.tls} onChange={(tls) => onChange({ ...c, tls })} />}
      </>}
      {c.type === 'smtp' && <>
        <div className="row gap">
          <Field label="Mail server"><input className="mono" value={c.host} placeholder="mail.lab.example" onChange={(e) => onChange({ ...c, host: e.target.value.trim() })} /></Field>
          <Field label="Security">
            <select value={c.security} onChange={(e) => { const security = e.target.value as typeof c.security; onChange({ ...c, security, port: { starttls: 587, tls: 465, none: 25 }[security] }) }}>
              <option value="starttls">STARTTLS</option><option value="tls">TLS from the start</option><option value="none">none (no login possible)</option>
            </select>
          </Field>
          <Field label="Port"><input type="number" min={1} max={65535} value={c.port} onChange={(e) => onChange({ ...c, port: Number(e.target.value) })} /></Field>
        </div>
        <div className="row gap">
          <Field label="User name (optional)"><input value={c.username ?? ''} autoComplete="off" onChange={(e) => onChange({ ...c, username: e.target.value || null })} /></Field>
          <SecretField label="Password" hint="Name of the entry with the password." value={c.secret ?? ''} placeholder="mail/password" onChange={(v) => onChange({ ...c, secret: v || null })} />
        </div>
        <div className="row gap">
          <Field label="From"><input type="email" value={c.sender} placeholder="proxer@lab.example" onChange={(e) => onChange({ ...c, sender: e.target.value.trim() })} /></Field>
          <Field label="To" hint="One address per line"><ListInput rows={2} value={c.to} onChange={(to) => onChange({ ...c, to })} /></Field>
        </div>
        {c.security !== 'none' && <TlsFields tls={c.tls} onChange={(tls) => onChange({ ...c, tls })} />}
      </>}
      <div role="group" aria-label="Events">
        <span className="field-label">Tell this channel about</span>
        {events.map(({ id, label, hint }) => (
          <label key={id} className="check"><input type="checkbox" checked={c.events.includes(id)} onChange={(x) => toggle(id, x.target.checked)} /><span>{label} <span className="muted small">{hint}</span></span></label>
        ))}
      </div>
    </div>
  )
}

function TelegramFields({ channel: c, onChange }: { channel: NotifyChannel & { type: 'telegram' }; onChange: (c: NotifyChannel) => void }) {
  const [tokens, setTokens] = useState<string[]>([])
  const [chats, setChats] = useState<TelegramChat[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = () => api.secrets().then((r) => setTokens(r.filter((s) => s.kind === 'token').map((s) => s.name))).catch(() => {})
  useEffect(() => { load() }, [])
  const bot = useRef(c.secret)  // the answer for a bot that is no longer chosen is not shown
  useEffect(() => { bot.current = c.secret }, [c.secret])
  const find = async () => {
    const asked = c.secret
    setBusy(true); setError(null); setChats(null)
    try { const { chats } = await api.telegramChats(asked); if (bot.current === asked) setChats(chats) }
    catch (e) { if (bot.current === asked) setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="stack tight">
      <WebhookPicker kind="telegram" label="Bot" startOpen={!c.secret} value={c.secret} hooks={tokens} suggest={c.name} onStored={load} onChange={(secret) => { setChats(null); setError(null); onChange({ ...c, secret }) }} />
      <Field label="Chat ID" hint="First write to the bot, or add it to the group and write something there: a bot cannot start a chat.">
        <span className="row gap center">
          <input className="mono grow" value={c.chat_id} placeholder="123456789" onChange={(e) => onChange({ ...c, chat_id: e.target.value.trim() })} />
          <button type="button" className="small" disabled={busy || !c.secret} onClick={find}>{busy ? 'Looking…' : 'Find the chat'}</button>
        </span>
      </Field>
      {error && <p role="alert" className="bad-text small">{error}</p>}
      {chats?.length === 0 && <p role="status" className="muted small">Nobody has written to the bot in the last 24 hours.</p>}
      {chats && chats.length > 0 && <div className="row gap center wrap" role="group" aria-label="Chats of the bot">
        {chats.map((x) => <button key={x.id} type="button" className="small" aria-pressed={x.id === c.chat_id} onClick={() => onChange({ ...c, chat_id: x.id })}>{x.name || x.id} <span className="muted">{x.type}</span></button>)}
      </div>}
    </div>
  )
}

function SecretField({ label, hint, value, placeholder, onChange }: { label: string; hint: string; value: string; placeholder: string; onChange: (v: string) => void }) {
  return (
    <Field label={label} hint={hint}>
      <span className="row gap center">
        <input className="mono grow" value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value.trim())} />
        <SecretRefButton plain onInsert={onChange} />
      </span>
    </Field>
  )
}

function TlsFields({ tls, onChange }: { tls: ChannelTLS; onChange: (t: ChannelTLS) => void }) {
  return (
    <details className="advanced" open={!tls.verify || !!tls.ca}>
      <summary>TLS certificate</summary>
      <div className="form">
        <label className="check"><input type="checkbox" checked={tls.verify} onChange={(e) => onChange({ ...tls, verify: e.target.checked })} /> Verify the certificate</label>
        {!tls.verify && !tls.ca && <p className="warn-text small">Without verification anyone on the network path can pose as this server and read the credentials. Better: paste the CA below.</p>}
        <Field label="CA certificate (PEM, optional)" hint="For a self-signed or private certificate.">
          <textarea className="mono" rows={3} spellCheck={false} value={tls.ca ?? ''} placeholder="-----BEGIN CERTIFICATE-----" onChange={(e) => onChange({ ...tls, ca: e.target.value || null })} />
        </Field>
      </div>
    </details>
  )
}
