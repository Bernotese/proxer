import { useEffect, useId, useRef, useState } from 'react'
import { api, sessionRestored } from '../api'
import { hasUnsavedChanges, reloadApp } from '../router'
import { PROVIDER_LOGIN, useLoginForm } from '../login'
import { ErrorBox, Led } from './ui'

/**
 * The login dialog on top of the page when the session ended while the app was in use. The page stays
 * mounted (and inert) underneath, so unsaved input survives. There are two ways out: sign in, or leave to
 * the login page. Signing in as the user who was signed in resumes; as another user it reloads the app,
 * because the page shows the previous user's view.
 */
export default function SessionExpired({ user, onResumed }: { user: string | null; onResumed: () => void }) {
  const box = useRef<HTMLFormElement>(null)
  const titleId = useId()
  const textId = useId()
  const done = (signedIn: string) => {
    if (user && signedIn !== user) { reloadApp(); return }
    sessionRestored()
    onResumed()
  }
  const { username, setUsername, password, setPassword, error, busy, locked, submit } = useLoginForm(done, user ?? undefined)
  // The provider's page needs a tab of its own, this one keeps its unsaved input.
  const [sso, setSso] = useState<string | null>(null)
  const [notYet, setNotYet] = useState(false)
  useEffect(() => { api.authStatus().then((s) => setSso(s.sso ?? null)).catch(() => {}) }, [])
  const resume = async () => {
    const s = await api.authStatus().catch(() => null)
    if (s?.logged_in && s.user) done(s.user)
    else setNotYet(true)
  }
  const other = !!user && username.trim().toLowerCase() !== user
  const unsaved = hasUnsavedChanges()

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    const el = box.current
    if (!el) return
    const focusable = () => Array.from(el.querySelectorAll<HTMLElement>('a[href], button:not(:disabled), input:not(:disabled)'))
    const home = () => el.querySelector<HTMLElement>('input[type=password]')?.focus()
    home()
    // Every key press stays here (first listener, capture phase): Tab cycles inside the dialog and the
    // page's own shortcuts (Escape in a dialog underneath, Ctrl+K, "/") never see it.
    const onKey = (e: KeyboardEvent) => {
      e.stopPropagation()
      if (!el.contains(document.activeElement)) { home(); if (e.key === 'Tab') e.preventDefault(); return }
      if (e.key !== 'Tab') return
      const f = focusable()
      if (!f.length) return
      const first = f[0], last = f[f.length - 1]
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
    }
    // Focus that ends up outside (a script, a click next to the dialog) comes back.
    const onFocus = (e: FocusEvent) => { if (!el.contains(e.target as Node)) home() }
    window.addEventListener('keydown', onKey, true)
    document.addEventListener('focusin', onFocus)
    return () => {
      window.removeEventListener('keydown', onKey, true)
      document.removeEventListener('focusin', onFocus)
      // the page is no longer inert once this dialog is gone: hand the focus back
      window.setTimeout(() => { if (before?.isConnected) before.focus() }, 0)
    }
  }, [])

  return (
    <div className="modal-backdrop session-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) e.preventDefault() }}>
      <form ref={box} className="card login session-expired" role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={textId} onSubmit={submit}>
        <div className="login-bar">
          <span className="brand"><span className="orb" aria-hidden="true" />PROXER</span>
          <span className="login-lamps" aria-hidden="true"><Led tone={error ? 'bad' : busy ? 'busy' : 'warn'} /> {error ? (locked ? 'locked' : 'refused') : busy ? 'checking' : 'session expired'}</span>
        </div>
        <div className="login-face">
          <h1 id={titleId}>Session expired</h1>
          <p className="muted" id={textId}>
            Sign in again to continue where you were. The page behind this dialog is kept as it is{unsaved ? ', including your unsaved changes' : ''}.
            {' '}A save or another action that was just refused is not repeated: press the button again.
          </p>
          <ErrorBox error={error} />
          {sso && <>
            <a className="btn-link" href={PROVIDER_LOGIN} target="_blank" rel="noreferrer">Sign in with {sso} (new tab)</a>
            <button type="button" onClick={resume}>I have signed in, continue</button>
            {notYet && <p className="warn-text small" role="status">There is no new session yet. Finish the login in the other tab first.</p>}
          </>}
          <label className="field">
            <span className="field-label">User name</span>
            <input autoComplete="username" value={username} spellCheck={false} onChange={(e) => setUsername(e.target.value)} />
          </label>
          {other && <p className="warn-text small" role="status">Signing in as another user than <code>{user}</code> reloads Proxer{unsaved ? ': the unsaved changes on this page are lost' : ''}.</p>}
          <label className="field">
            <span className="field-label">Password</span>
            <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
          </label>
          <button className="primary" type="submit" disabled={busy || !password}>{busy ? 'Signing in…' : 'Sign in'}</button>
          <button type="button" className="link" onClick={() => {
            if (unsaved && !window.confirm('Leave to the login page? The unsaved changes on this page are lost.')) return
            reloadApp()
          }}>Leave to the login page</button>
        </div>
      </form>
    </div>
  )
}
