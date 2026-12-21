import { useState } from 'react'
import { api, ApiError } from './api'

export const PROVIDER_LOGIN = '/api/auth/oidc/login'
/** Why a login through the provider did not work: the backend's codes (oidc.py, oidc_api.py). */
const PROVIDER_ERRORS: Record<string, string> = {
  no_role: 'None of your groups at the login provider has a role in Proxer. Ask an admin.',
  disabled: 'Your account is disabled in Proxer. Ask an admin.',
  cancelled: 'The login provider did not let you in, or the login was cancelled.',
  expired: 'That login took too long or was started in another browser. Try again.',
  provider: 'The login provider does not answer as it should. The Proxer log has the details.',
}

/** The reason in the address after coming back from the provider (?login=...), as a text; it is taken out of
 * the address, so a reload does not show it again. */
export function providerError(): string | null {
  const code = new URLSearchParams(window.location.search).get('login')
  if (!code) return null
  window.history.replaceState(null, '', window.location.pathname + window.location.hash)
  return PROVIDER_ERRORS[code] ?? 'The login through the provider failed. The Proxer log has the details.'
}

/**
 * The state of a login form (the login page and the "session expired" dialog): the fields, the API's
 * error and whether it was the lockout. `onLogin` gets the user name the API signed in.
 */
export function useLoginForm(onLogin: (user: string) => void, initialUser?: string) {
  const [username, setUsername] = useState(() => initialUser ?? localStorage.getItem('proxer:last-user') ?? 'admin')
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
      const r = await api.login(username.trim().toLowerCase(), password)
      localStorage.setItem('proxer:last-user', username.trim().toLowerCase())
      setPassword('')
      onLogin(r.user ?? username.trim().toLowerCase())
    } catch (err) {
      setError((err as Error).message)
      setLocked(err instanceof ApiError && err.status === 429)
      setPassword('')
    } finally {
      setBusy(false)
    }
  }
  return { username, setUsername, password, setPassword, error, busy, locked, submit }
}
