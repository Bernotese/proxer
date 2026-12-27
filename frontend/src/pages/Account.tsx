import { useState } from 'react'
import { plural } from '../hub'
import { api } from '../api'
import { Card, ErrorBox, Field } from '../components/ui'
import { useMe, useRole } from '../me'

/** The account of whoever is signed in. Everybody has this page, also an account limited to some machines (access.py). */
export default function Account({ authEnabled, minPassword }: { authEnabled: boolean; minPassword: number }) {
  const { limited } = useRole()
  return (
    <>
      <header className="page-head"><div><h1>Your account</h1><p>{limited ? 'Your login. The settings of Proxer are kept by somebody with access to every machine.' : 'Your own login. Other accounts are managed by an admin under Users.'}</p></div></header>
      {authEnabled ? <PasswordCard minPassword={minPassword} />
        : <Card title="No login"><p className="muted small">The login is switched off here, so there is no account and no password. Everybody who reaches this address can change everything.</p></Card>}
    </>
  )
}

function PasswordCard({ minPassword }: { minPassword: number }) {
  const me = useMe()
  const { admin } = useRole()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [repeat, setRepeat] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const [revoke, setRevoke] = useState(false)

  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    setDone(null)
    if (next !== repeat) { setError('The new passwords do not match.'); return }
    try {
      const r = await api.changePassword(current, next, revoke)
      setCurrent(''); setNext(''); setRepeat('')
      setDone(`Changed. Your other sessions are now logged out${me?.owner ? ' (and, for the owner account, everyone else too)' : ''}.${revoke ? ` ${plural(r.tokens_revoked ?? 0, 'API token')} revoked; the CLI's own token is kept.` : ''}`)
    } catch (err) { setError((err as Error).message) }
  }

  if (me?.sso) return <Card id="s-password" title={`Your login (${me.name})`}><p className="muted small">You log in through the login provider: your password and your groups are kept there. Logging out here ends the session in Proxer, not the one at the provider.</p></Card>
  return (
    <Card id="s-password" title={`Your password${me ? ` (${me.name})` : ''}`}>
      <form className="form" onSubmit={save}>
        <ErrorBox error={error} />
        <Field label="Current password"><input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} /></Field>
        <div className="row gap">
          <Field label="New password" hint={`At least ${minPassword} characters.`}><input type="password" autoComplete="new-password" minLength={minPassword} value={next} onChange={(e) => setNext(e.target.value)} /></Field>
          <Field label="Repeat new password"><input type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} /></Field>
        </div>
        {admin && <label className="check"><input type="checkbox" checked={revoke} onChange={(e) => setRevoke(e.target.checked)} /> Also revoke all API tokens (the CLI's own token is kept)</label>}
        <div className="row gap center">
          <button type="submit" disabled={!current || !next || !repeat}>Change password</button>
          {done && <span className="ok-text small" role="status">{done}</span>}
        </div>
      </form>
    </Card>
  )
}
