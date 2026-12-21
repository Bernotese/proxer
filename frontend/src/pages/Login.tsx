import { useState } from 'react'
import { PROVIDER_LOGIN, providerError, useLoginForm } from '../login'
import { ErrorBox, Led } from '../components/ui'

export default function Login({ configured, sso, onLogin }: { configured: boolean; sso?: string | null; onLogin: () => void }) {
  const { username, setUsername, password, setPassword, error, busy, locked, submit } = useLoginForm(onLogin)
  const [refused] = useState(providerError)

  return (
    <div className="login-wrap">
      <form className="card login" onSubmit={submit}>
        <div className="login-bar">
          <span className="brand"><span className="orb" aria-hidden="true" />PROXER</span>
          <span className="login-lamps" aria-hidden="true"><Led tone={configured ? (error ? 'bad' : busy ? 'busy' : 'ok') : 'warn'} /> {configured ? (error ? (locked ? 'locked' : 'refused') : busy ? 'checking' : 'ready') : 'setup'}</span>
        </div>
        <div className="login-face">
          {configured ? (
            <>
              <h1>Sign in</h1>
              <p className="muted">Proxer manages the machines, images and modules of this homelab.</p>
              <ErrorBox error={error ?? refused} />
              {sso && <a className="btn-link" href={PROVIDER_LOGIN}>Sign in with {sso}</a>}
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
