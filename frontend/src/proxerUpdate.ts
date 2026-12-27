import { useEffect, useSyncExternalStore } from 'react'
import { api } from './api'
import type { UpdateStatus } from './types'

/**
 * The newer release of Proxer itself, for the line in the side bar of admins. The server looks for one every day by
 * itself; this only reads what it found last.
 */
let release: string | null = null
const listeners = new Set<() => void>()
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }

/** Takes an answer of GET /api/update, whoever asked. */
export function noteRelease(s: UpdateStatus | null) {
  const next = s?.target.state === 'update' ? s.target.version : null
  if (next === release) return
  release = next
  for (const l of listeners) l()
}
export const useNewRelease = () => useSyncExternalStore(subscribe, () => release)

const POLL_MS = 15 * 60_000
/** Asks now and then, once in the shell and only for an admin. */
export function useReleaseWatch(admin: boolean) {
  useEffect(() => {
    if (!admin) { noteRelease(null); return }
    let stop = false
    const ask = () => { if (!document.hidden) api.updateStatus().then((s) => { if (!stop) noteRelease(s) }).catch(() => {}) }
    ask()
    const timer = window.setInterval(ask, POLL_MS)
    return () => { stop = true; window.clearInterval(timer) }
  }, [admin])
}
