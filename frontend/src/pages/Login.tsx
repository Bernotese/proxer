import { useState } from 'react'
import { api, ApiError } from '../api'
import { ErrorBox, Led } from '../components/ui'

export default function Login({ configured, onLogin }: { configured: boolean; onLogin: () => void }) {
  const [username, setUsername] = useState(() => localStorage.getItem('proxer:last-user') ?? 'admin')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // 429 = too many failed logins; anything else (a wrong password) is only "refused"
  const [locked, setLocked] = useState(false)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    setLocked(false)
    try {
      await api.login(username.trim().toLowerCase(), password)
      localStorage.setItem('proxer:last-user', username.trim().toLowerCase())
      onLogin()
    } catch (err) {
      setError((err as Error).message)
      setLocked(err instanceof ApiError && err.status === 429)
      setPassword('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-wrap">
      <form className="card login" onSubmit={submit}>
        <div className="login-bar">
          <span className="brand"><span className="brand-tape">Proxer</span></span>
          <span className="login-lamps" aria-hidden="true"><Led tone={configured ? (error ? 'bad' : busy ? 'busy' : 'ok') : 'warn'} /> {configured ? (error ? (locked ? 'locked' : 'refused') : busy ? 'checking' : 'ready') : 'setup'}</span>
        </div>
        <div className="login-face">
          {configured ? (
            <>
              <h1>Sign in</h1>
              <p className="muted">Proxer manages the machines, images and modules of this homelab.</p>
              <ErrorBox error={error} />
              <label className="field">
                <span className="field-label">User name</span>
                <input autoComplete="username" value={username} spellCheck={false}
                  onChange={(e) => setUsername(e.target.value)} />
              </label>
              <label className="field">
                <span className="field-label">Password</span>
                <input type="password" autoComplete="current-password" autoFocus value={password}
                  onChange={(e) => setPassword(e.target.value)} />
              </label>
              <button className="primary" type="submit" disabled={busy || !password}>{busy ? 'Signing in…' : 'Sign in'}</button>
            </>
          ) : (
            <>
              <h1>Set an admin password</h1>
              <p className="muted">No admin password is set yet. Open a shell in the Proxer container and run:</p>
              <pre className="code">proxer passwd</pre>
              <button type="button" onClick={onLogin}>I have set it, reload</button>
            </>
          )}
        </div>
      </form>
    </div>
  )
}
