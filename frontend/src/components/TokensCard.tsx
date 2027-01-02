import { useEffect, useRef, useState } from 'react'
import { saved } from './Saved'
import { ask } from './Confirm'
import DocsLink from './DocsLink'
import { api } from '../api'
import { copyText } from '../copy'
import type { ApiToken, TokenScope } from '../types'
import { Icon } from './icons'
import { Card, ErrorBox } from './ui'
import { stampOf } from '../time'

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
      <p className="muted small"><strong>read</strong> only looks, <strong>write</strong> changes and rolls out but cannot touch tokens or settings, <strong>admin</strong> can do everything, <strong>secrets</strong> reaches only the secret store.</p>
      <p className="muted small">MCP server for AI agents: <code>{window.location.origin}/api/mcp</code>. <DocsLink to="agents" /></p>
      {created && (
        <div className="warn small token-secret"><span>Token <strong>{created.name}</strong> is shown only once. Copy it now:</span><code className="break">{created.token}</code>
          <button className="small" style={{ alignSelf: "flex-start" }} onClick={() => { void copyText(created.token).then(() => setCopied(true)) }}>{copied ? 'Copied' : 'Copy'}</button></div>
      )}
      {tokens.length > 0 && (
        <table className="table fold">
          <thead><tr><th>Token</th><th>May</th><th>Secrets</th><th>Last used</th><th>Expires</th><th>Deletions</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {tokens.map((t) => (
              <tr key={t.name}>
                <td><code>{t.name}</code><div className="muted small">created {new Date(t.created * 1000).toLocaleDateString()}</div></td>
                <td><span className="chip tag">{t.scope}</span></td>
                <td className="small">{t.scope === 'admin' ? '—' : t.envs?.length
                  ? t.envs.map((g) => <span key={g.env} className="chip" title={`${g.level} in ${g.name}`}><Icon name="key" size={12} />{g.name}: {g.level}</span>)
                  : <span className="muted">no secrets</span>}</td>
                <td className="small">{t.last_used ? <><span className="fold-word">last used </span>{stampOf(t.last_used)}</> : <span className="muted">never used</span>}</td>
                <td className="small">{t.expires ? <><span className="fold-word">expires </span>{new Date(t.expires * 1000).toLocaleDateString()}</> : <span className="muted">no expiry</span>}</td>
                <td>{t.scope !== 'read' && <label className="check small"><input type="checkbox" checked={t.approve_deletes} onChange={() => change(t)} aria-label={`Deletions of ${t.name} need approval`} /><span><span className="fold-word">deletions </span>need approval</span></label>}</td>
                <td><button className="small" aria-label={`Revoke ${t.name}`} onClick={() => revoke(t.name)}>Revoke</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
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
          <span>Deletions need approval <span className="muted">(they wait under <a href="#/rollout/~deletions">Rollout &gt; Deletions</a> until a person approves them)</span></span>
        </label>
      )}
    </Card>
  )
}
