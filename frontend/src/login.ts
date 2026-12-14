import { useState } from 'react'
import { api, ApiError } from './api'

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
