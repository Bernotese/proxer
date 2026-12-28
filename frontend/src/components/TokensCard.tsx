import { useEffect, useRef, useState } from 'react'
import { saved } from './Saved'
import { ask } from './Confirm'
import { api } from '../api'
import { copyText } from '../copy'
import type { ApiToken, TokenScope } from '../types'
import { Icon } from './icons'
import { Card, ErrorBox } from './ui'

/** The API tokens of scripts, the CLI and AI agents (admins). `onChanged`: one was created or revoked. */
export function TokensCard({ onChanged }: { onChanged: () => void }) {
  const [tokens, setTokens] = useState<ApiToken[]>([])
  const [name, setName] = useState('')
  const [scope, setScope] = useState<TokenScope>('write')
  const [days, setDays] = useState('')
  const [asks, setAsks] = useState(true)
  const [created, setCreated] = useState<{ name: string; token: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const asked = useRef(0) // an older answer must not put an old setting back
  const load = () => { const mine = ++asked.current; return api.tokens().then((t) => { if (mine === asked.current) setTokens(t) }).catch((e) => setError(e.message)) }
  useEffect(() => { load() }, [])
  const create = async () => {
    setError(null)
    try { setCopied(false); setCreated(await api.createToken(name, scope, days ? Number(days) : null, scope !== 'read' && asks)); setName(''); setDays(''); load(); onChanged() } catch (e) { setError((e as Error).message) }
  }
  const change = async (t: ApiToken) => {
    if (t.approve_deletes && !await ask(`Let ${t.name} delete on its own? Nobody is asked any more before it destroys a machine or removes something.`, { action: 'Let it delete', danger: true })) return
    setError(null)
    try { await api.changeToken(t.name, !t.approve_deletes); await load(); saved() } catch (e) { setError((e as Error).message) }
  }
  const revoke = async (n: string) => {
    if (!await ask(`Revoke token ${n}? Scripts using it stop working.`, { action: 'Revoke', danger: true })) return
    try { await api.revokeToken(n); if (created?.name === n) setCreated(null); load(); onChanged() } catch (e) { setError((e as Error).message) }
  }
  return (
    <Card id="s-tokens" title="API tokens" actions={<a className="small" href="/api/docs" target="_blank" rel="noreferrer">API docs</a>}>
      <ErrorBox error={error} />
      <p className="muted small">For scripts, the CLI and AI agents: <code>Authorization: Bearer &lt;token&gt;</code>. Everything the UI does works through the API.
        Scopes: <strong>read</strong> only looks, <strong>write</strong> can change and roll out but not touch tokens or settings, <strong>admin</strong> can do everything,{' '}
        <strong>secrets</strong> reaches only the secret store. Which secrets a token that is not admin may list, read or write is set per environment on the <a href="#/secrets">Secrets</a> page.</p>
      <p className="muted small">AI agents can also use Proxer as an <strong>MCP server</strong> at <code>{window.location.origin}/api/mcp</code> with the same token, e.g. <code>claude mcp add --transport http proxer {window.location.origin}/api/mcp --header &quot;Authorization: Bearer &lt;token&gt;&quot;</code>. The token's scope decides which tools it gets.</p>
      {created && (
        <div className="warn small token-secret"><span>Token <strong>{created.name}</strong> is shown only once. Copy it now:</span><code className="break">{created.token}</code>
          <button className="small" style={{ alignSelf: "flex-start" }} onClick={() => { void copyText(created.token).then(() => setCopied(true)) }}>{copied ? 'Copied' : 'Copy'}</button></div>
      )}
      {tokens.map((t) => (
        <div key={t.name} className="list-row">
          <span><code>{t.name}</code> <span className="chip tag">{t.scope}</span>{' '}
            {t.scope !== 'admin' && (t.envs?.length
              ? t.envs.map((g) => <span key={g.env} className="chip" title={`${g.level} in ${g.name}`}><Icon name="key" size={12} />{g.name}: {g.level}</span>)
              : <span className="muted small">no secrets · </span>)}
            {' '}<span className="muted small">created {new Date(t.created * 1000).toLocaleDateString()} · {t.expires ? `expires ${new Date(t.expires * 1000).toLocaleDateString()}` : 'no expiry'} · {t.last_used ? `last used ${new Date(t.last_used * 1000).toLocaleString()}` : 'never used'}</span></span>
          <span className="row gap center">
            {t.scope !== 'read' && <label className="check small"><input type="checkbox" checked={t.approve_deletes} onChange={() => change(t)} aria-label={`Deletions of ${t.name} need approval`} />Deletions need approval</label>}
            <button onClick={() => revoke(t.name)}>Revoke</button>
          </span>
        </div>
      ))}
      <div className="row gap wrap" style={{ marginTop: 12 }}>
        <input style={{ flex: '1 1 200px' }} placeholder="token name, e.g. laptop-cli" aria-label="Name of the new token" value={name} onChange={(e) => setName(e.target.value)} />
        <select style={{ width: 130, flex: "0 0 auto" }} value={scope} onChange={(e) => setScope(e.target.value as TokenScope)} title="What the token may do" aria-label="What the token may do">
          <option value="read">read</option><option value="write">write</option><option value="admin">admin</option><option value="secrets">secrets only</option>
        </select>
        <input className="num" type="number" min={1} placeholder="days" aria-label="Expires after days" title="Expires after this many days (empty = never)" value={days} onChange={(e) => setDays(e.target.value)} />
        <button disabled={!name} onClick={create}>Create token</button>
      </div>
      {scope !== 'read' && (
        <label className="check small" style={{ marginTop: 8 }}>
          <input type="checkbox" checked={asks} onChange={(e) => setAsks(e.target.checked)} />
          <span>Deletions need approval <span className="muted">(what the new token deletes waits under <a href="#/deletions">Deletions</a> until a person approves it. Switch it off for scripts that nobody watches.)</span></span>
        </label>
      )}
    </Card>
  )
}
