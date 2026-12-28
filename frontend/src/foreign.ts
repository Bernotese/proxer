import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { useRole } from './me'
import type { ForeignGuest, ForeignGuests } from './types'

/** What is on Proxmox and not in Proxer. Null: not known (yet), or not for this account. */
export function useForeignGuests(): [ForeignGuests | null, () => void] {
  const { limited } = useRole()
  const [found, setFound] = useState<ForeignGuests | null>(null)
  const load = useCallback(() => { if (!limited) api.guests().then(setFound).catch(() => {}) }, [limited])
  useEffect(load, [load])
  return [found, load]
}

export const matchesGuest = (g: ForeignGuest, q: string) => q.toLowerCase().split(/\s+/).filter(Boolean).every((w) =>
  (w.startsWith('#') ? g.tags.some((t) => t.toLowerCase().includes(w.slice(1))) : g.name.toLowerCase().includes(w) || String(g.vmid).startsWith(w)))

/** Where the web interface is, from what somebody typed: the scheme and the port a proxy host needs. Null: no web address. */
export function webParts(web: string): { scheme: 'http' | 'https'; port: number } | null {
  try {
    const u = new URL(web.replace('{address}', '192.0.2.1'))
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null
    const scheme = u.protocol === 'https:' ? 'https' : 'http'
    return { scheme, port: Number(u.port) || (scheme === 'https' ? 443 : 80) }
  } catch { return null }
}
