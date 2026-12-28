import { useEffect, useState } from 'react'
import { onWrite, seen } from './answers'
import { api } from './api'
import { useRole } from './me'
import type { Deletion } from './types'

const POLL_MS = 60_000

/** What tokens asked to delete, waiting and decided. Empty for an account that is limited to some machines. */
export function useDeletions(): Deletion[] {
  const { limited } = useRole()
  const [rows, setRows] = useState<Deletion[]>(() => seen<Deletion[]>('/api/deletions') ?? [])
  useEffect(() => {
    if (limited) return
    let gone = false
    const load = () => { api.deletions().then((r) => { if (!gone) setRows(r) }).catch(() => {}) }
    load()
    const timer = window.setInterval(() => { if (!document.hidden) load() }, POLL_MS), off = onWrite(load)
    return () => { gone = true; window.clearInterval(timer); off() }
  }, [limited])
  return limited ? [] : rows
}

/** One line for those that wait for this person, or null. */
export function askedText(rows: Deletion[]): { text: string; detail: string } | null {
  const asked = rows.filter((d) => d.status === 'waiting' && d.can_decide)
  if (asked.length === 0) return null
  if (asked.length === 1) return { text: `Waits for you: ${asked[0].title}`, detail: `asked for by the token ${asked[0].token}` }
  const names = asked.map((d) => d.title)
  return { text: `${asked.length} deletions wait for your approval`, detail: names.slice(0, 2).join(', ') + (names.length > 2 ? ` and ${names.length - 2} more` : '') }
}
