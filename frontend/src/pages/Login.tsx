import { useState } from 'react'
import { api } from '../api'
import { ErrorBox } from '../components/ui'

export default function Login({ configured, onLogin }: { configured: boolean; onLogin: () => void }) {
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await api.login(password)
      onLogin()
    } catch (err) {
      setError((err as Error).message)
      setPassword('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-wrap">
      <form className="card login" onSubmit={submit}>
        <div className="brand"><span className="logo">P</span> Proxer</div>
        {configured ? (
          <>
            <p className="muted">Sign in as admin to manage your machines.</p>
            <ErrorBox error={error} />
            <label className="field">
              <span className="field-label">Password</span>
              <input type="password" autoComplete="current-password" autoFocus value={password}
                onChange={(e) => setPassword(e.target.value)} />
            </label>
            <button className="primary" type="submit" disabled={busy || !password}>{busy ? 'Signing in…' : 'Sign in'}</button>
          </>
        ) : (
          <>
            <p>No admin password is set yet.</p>
            <p className="muted">Open a shell in the Proxer container and run:</p>
            <pre className="code">proxer passwd</pre>
            <button type="button" onClick={onLogin}>I've set it, reload</button>
          </>
        )}
      </form>
    </div>
  )
}
