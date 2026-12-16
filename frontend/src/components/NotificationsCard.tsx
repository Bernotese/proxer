import { useEffect, useState } from 'react'
import { api } from '../api'
import { Icon } from './icons'
import { SecretRefButton } from './SecretRef'
import { Card, Empty, Field, FormArea, Led, ListInput } from './ui'
import type { ChannelStatus, ChannelTLS, NotifyChannel, NotifyEvent } from '../types'

const EVENTS: [NotifyEvent, string, string][] = [
  ['run_failed', 'Any run failed', 'Started by hand, by a schedule, by the API or as a job. A drift or update check that keeps failing on its schedule is reported once.'],
  ['image_failed', 'Image build failed', 'Also inside a job that allows the step to fail'],
  ['certificate_failed', 'Certificate renewal failed', 'Also the first issue'],
  ['backup_failed', 'Backup step failed', 'Backups that run as a step of a job; the nightly backup timer of the container is not seen here'],
  ['drift', 'New drift', 'Only what the last drift check did not have'],
  ['vulns', 'New vulnerabilities', 'From the severity set under Checks and alerts'],
]
const TYPE_LABEL: Record<NotifyChannel['type'], string> = { discord: 'Discord', ntfy: 'ntfy', smtp: 'E-mail' }
const ALL = EVENTS.map(([e]) => e)
const TLS: ChannelTLS = { verify: true, ca: null }

function fresh(type: NotifyChannel['type'], name: string): NotifyChannel {
  if (type === 'discord') return { type, name, events: ALL, secret: '', mention: null }
  if (type === 'ntfy') return { type, name, events: ALL, url: 'https://ntfy.sh', topic: '', topic_secret: null, secret: null, tls: TLS }
  return { type, name, events: ALL, host: '', port: 587, security: 'starttls', username: null, secret: null, sender: '', to: [], tls: TLS }
}

const where = (c: NotifyChannel) => c.type === 'discord' ? c.secret : c.type === 'ntfy' ? `${c.url}/${c.topic || '•••'}` : c.host && `${c.to.join(', ')} via ${c.host}`

/** Global notification channels: part of the settings, saved with the page's "Save & commit". */
export function NotificationsCard({ channels, hooks, publicUrl, admin, onChange }: {
  channels: NotifyChannel[]; hooks: string[]; publicUrl?: string | null; admin: boolean; onChange: (c: NotifyChannel[]) => void
}) {
  const [open, setOpen] = useState<number | null>(null)
  const [status, setStatus] = useState<Record<string, ChannelStatus>>({})
  const [tests, setTests] = useState<Record<number, 'running' | { ok: boolean; message: string }>>({})
  useEffect(() => { if (admin) api.notificationStatus().then(setStatus).catch(() => {}) }, [admin])

  const put = (i: number, c: NotifyChannel) => { setTests((t) => { const n = { ...t }; delete n[i]; return n }); onChange(channels.map((x, n) => (n === i ? c : x))) }
  const add = (type: NotifyChannel['type']) => {
    let name: string = type === 'smtp' ? 'mail' : type
    for (let n = 2; channels.some((c) => c.name.toLowerCase() === name); n++) name = `${type === 'smtp' ? 'mail' : type}-${n}`
    onChange([...channels, fresh(type, name)])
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
    <Card id="s-notifications" title="Notifications">
      <p className="muted small">Where Proxer reports problems by itself. Messages hold names, a status and a link, never log output. Changes count after <strong>Save &amp; commit</strong>.</p>
      {channels.length === 0 && <Empty title="No channel yet">Nothing is sent. Discord messages a job sends itself are set in that job.</Empty>}
      {channels.length > 0 && !publicUrl && <p className="warn-text small">Set the Public URL under Engine to get links in the messages.</p>}
      {channels.map((c, i) => {
        const t = tests[i], last = status[c.name]
        return (
          <div key={i}>
            <div className="list-row channel-row">
              <span className="row gap center wrap">
                {last && <span title={`Last message ${new Date(last.at * 1000).toLocaleString()}${last.error ? `: ${last.error}` : ''}`}><Led tone={last.ok ? 'ok' : 'bad'} label={last.ok ? 'last message sent' : 'last message failed'} /></span>}
                <strong>{c.name || '(no name)'}</strong><span className="chip tag">{TYPE_LABEL[c.type]}</span>
                <span className="muted small break">{where(c)}</span>
                <span className="muted small">{c.events.length === ALL.length ? 'all events' : `${c.events.length} of ${ALL.length} events`}</span>
              </span>
              {admin && <span className="row gap">
                <button disabled={t === 'running'} onClick={() => test(i)}>{t === 'running' ? 'Sending…' : 'Send test'}</button>
                <button aria-expanded={open === i} onClick={() => setOpen(open === i ? null : i)}><Icon name="edit" size={14} />{open === i ? 'Close' : 'Edit'}</button>
                <button className="danger" onClick={() => remove(i)}>Remove</button>
              </span>}
            </div>
            {t && t !== 'running' && <p role="status" className={t.ok ? 'ok-text small' : 'bad-text small'}>{t.message}</p>}
            {last?.error && !t && <p className="bad-text small">Last message failed: {last.error}</p>}
            {open === i && <FormArea readOnly={!admin}><ChannelForm channel={c} hooks={hooks} onChange={(n) => put(i, n)} /></FormArea>}
          </div>
        )
      })}
      {admin && <div className="row gap center wrap" style={{ marginTop: 12 }}>
        <span className="muted small">Add a channel:</span>
        {(['discord', 'ntfy', 'smtp'] as const).map((t) => <button key={t} onClick={() => add(t)}>+ {TYPE_LABEL[t]}</button>)}
      </div>}
    </Card>
  )
}

function ChannelForm({ channel: c, hooks, onChange }: { channel: NotifyChannel; hooks: string[]; onChange: (c: NotifyChannel) => void }) {
  const toggle = (e: NotifyEvent, on: boolean) => onChange({ ...c, events: ALL.filter((x) => (x === e ? on : c.events.includes(x))) })
  return (
    <div className="form channel-form">
      <Field label="Name"><input value={c.name} maxLength={40} onChange={(e) => onChange({ ...c, name: e.target.value })} /></Field>
      {c.type === 'discord' && (
        <div className="row gap">
          <Field label="Webhook" hint="From the secret store (kind URL). Add one under Secrets, or in a job's Discord card.">
            <select value={c.secret} onChange={(e) => onChange({ ...c, secret: e.target.value })}>
              <option value="">– pick –</option>
              {[...new Set([...hooks, ...(c.secret ? [c.secret] : [])])].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </Field>
          <Field label="Mention (optional)" hint="@here, @everyone, <@user id> or <@&role id>"><input value={c.mention ?? ''} placeholder="nobody" onChange={(e) => onChange({ ...c, mention: e.target.value || null })} /></Field>
        </div>
      )}
      {c.type === 'ntfy' && <>
        <div className="row gap">
          <Field label="Server" hint="Root URL without the topic. Your own server may be a private address."><input className="mono" value={c.url} onChange={(e) => onChange({ ...c, url: e.target.value.trim() })} /></Field>
          {c.topic_secret === null
            ? <Field label="Topic" hint="Up to 64 letters, digits, - and _. Stored in git."><input className="mono" value={c.topic ?? ''} onChange={(e) => onChange({ ...c, topic: e.target.value.trim() })} /></Field>
            : <SecretField label="Secret with the topic" hint="The value of this entry is the topic." value={c.topic_secret} placeholder="ntfy/topic" onChange={(v) => onChange({ ...c, topic_secret: v })} />}
        </div>
        <label className="check"><input type="checkbox" checked={c.topic_secret !== null} onChange={(e) => onChange({ ...c, topic: e.target.checked ? null : '', topic_secret: e.target.checked ? '' : null })} /> Keep the topic in the secret store</label>
        {c.topic_secret === null && !c.secret && <p className="warn-text small">Without access control on the server, anyone who knows the topic can read the messages and send their own: keep it in the secret store.</p>}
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
        {EVENTS.map(([e, label, hint]) => (
          <label key={e} className="check"><input type="checkbox" checked={c.events.includes(e)} onChange={(x) => toggle(e, x.target.checked)} /><span>{label} <span className="muted small">{hint}</span></span></label>
        ))}
      </div>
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
