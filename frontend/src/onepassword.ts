import { useEffect, useState } from 'react'
import { api } from './api'
import { useMe } from './me'
import type { Tone } from './components/ui'
import type { OnePasswordStatus } from './types'

/** Is 1Password the secret store, for admins (null: not an admin, or not known). Asked again while secrets are on their way. */
export function useOnePassword(): [OnePasswordStatus | null, (s: OnePasswordStatus) => void] {
  const admin = !!useMe()?.admin
  const [status, setStatus] = useState<OnePasswordStatus | null>(null)
  const moving = !!status?.on && !status.last_error && (!!status.syncing || !!status.pending || !!status.waiting_deletes || !!status.tidy?.waiting || !status.last_sync)
  useEffect(() => {
    if (!admin) return
    let gone = false
    const look = () => api.onepassword().then((s) => { if (!gone) setStatus(s) }).catch(() => {})
    if (!moving) { void look(); return () => { gone = true } }
    const t = window.setInterval(look, 3000)
    return () => { gone = true; window.clearInterval(t) }
  }, [admin, moving])
  return [admin ? status : null, setStatus]
}

const count = (n: number, what: string) => `${n} ${what}${n === 1 ? '' : 's'}`

/** The one line about the state of the connection. */
export function storeState(s: OnePasswordStatus): { tone: Tone | 'none'; label: string } {
  if (!s.on) return { tone: 'none', label: 'off' }
  if (s.last_error) return { tone: s.last_error.kind === 'limit' ? 'warn' : 'bad', label: s.last_error.kind === 'limit' ? 'waiting' : 'not in step' }
  if (s.pending) return { tone: 'busy', label: `${s.entries - s.pending} of ${count(s.entries, 'secret')} transferred` }
  if (s.tidy?.waiting) return { tone: 'busy', label: `changing ${count(s.tidy.waiting, 'item')}` }
  if (s.missing?.length || s.failed?.length || s.leftover?.length) return { tone: 'warn', label: 'needs a look' }
  return { tone: 'ok', label: 'in step' }
}

const TYPES: Record<string, string> = { ApiCredentials: 'API credential', SecureNote: 'Secure note', SshKey: 'SSH key' }
/** A type of item the way the 1Password app calls it. */
export const itemType = (type: string) => TYPES[type] ?? type

/** What becomes of the secrets when these vaults are chosen; the button says the rest. */
export function planText(now: OnePasswordStatus, vault: { title: string; items?: number }, shared: { title: string; items?: number } | null): string[] {
  const out = [`${count(now.entries, 'secret')} ${now.entries === 1 ? 'goes' : 'go'} to the vault “${vault.title}”${shared ? `, and those agents may read to “${shared.title}”` : ''}.`]
  for (const v of [vault, shared]) {
    if (v?.items && ![now.vault?.title, now.shared?.title].includes(v.title)) {
      out.push(`“${v.title}” holds ${count(v.items, 'item')} already, which Proxer takes in as secrets. Where the names are the same, the value from Proxer is written over the one there, and so are notes and tags if it has any.`)
    }
  }
  return out
}
