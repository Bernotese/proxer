import { useEffect, useRef, useState, useTransition } from 'react'
import { movedTo } from './nav'

const decode = (s: string) => { try { return decodeURIComponent(s) } catch { return s } }
const parse = () => window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decode)

/** An old address becomes the one the page has today, without an entry of its own in the browser's history. */
const settle = () => {
  const now = movedTo(parse())
  if (now) window.history.replaceState(null, '', `#/${now.map(encodeURIComponent).join('/')}`)
}

/** Set while an editor has unsaved changes (see useDirtyGuard): the question asked before leaving the page. */
let leaveGuard: string | null = null
export const setLeaveGuard = (question: string | null) => { leaveGuard = question }

export const hasUnsavedChanges = () => leaveGuard !== null

/** Reload the app without the "unsaved changes" question (the user was told what is lost and chose it). */
let reloading = false
export const reloadApp = () => { reloading = true; leaveGuard = null; window.location.reload() }

const SLOW_MS = 80

/**
 * The route, and `leaving`: another page was chosen and its file is still on its way. The old page stays until then,
 * so it must not take edits any more: they would be lost with it.
 */
/** The address the router holds as the current one; put back when a person stays on a page with unsaved changes. */
let current = ''

/**
 * Another address for the page that is open, without leaving it: no hashchange, the page keeps its state, and "stay"
 * after the question about unsaved changes puts this one back.
 */
export const replaceAddress = (path: string) => { current = `#${path}`; window.history.replaceState(null, '', current) }

export function useRouting(): { route: string[]; leaving: boolean } {
  const [at, setAt] = useState(() => { settle(); return { hash: window.location.hash, route: parse() } })
  const [pending, startMove] = useTransition()
  const [slow, setSlow] = useState(false)
  const shown = useRef(at.hash)
  const confirmed = useRef<string | null>(null)  // the question that was answered with "leave", until the page is gone
  useEffect(() => { shown.current = at.hash; confirmed.current = null }, [at])
  useEffect(() => {
    if (!pending) return
    const t = window.setTimeout(() => setSlow(true), SLOW_MS)
    return () => { window.clearTimeout(t); setSlow(false) }
  }, [pending])
  useEffect(() => {
    current = window.location.hash
    const on = () => {
      settle()
      if (window.location.hash === current) return
      if (leaveGuard && !window.confirm(leaveGuard)) {
        // stay: put the old address back without another hashchange, the page keeps its state
        window.history.replaceState(null, '', current || '#/')
        return
      }
      current = window.location.hash
      // back on the page that never left: its form is as unsaved as before
      if (current === shown.current) leaveGuard ??= confirmed.current
      else { confirmed.current = leaveGuard ?? confirmed.current; leaveGuard = null }
      // the old page stays until the new one is ready, and a click in between is not blocked
      startMove(() => setAt({ hash: current, route: parse() }))
    }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return { route: at.route, leaving: pending && slow }
}

export const useRoute = () => useRouting().route

export const go = (path: string) => { window.location.hash = path }

/**
 * Guards a form with unsaved changes: asks before the hash route changes and before the tab closes.
 * Returns `leave`, to call right before a navigation the form itself starts after saving.
 */
export function useDirtyGuard(dirty: boolean, question = 'You have unsaved changes. Leave without saving?') {
  useEffect(() => {
    if (!dirty) return
    setLeaveGuard(question)
    const onUnload = (e: BeforeUnloadEvent) => { if (!reloading) e.preventDefault() }
    window.addEventListener('beforeunload', onUnload)
    return () => { setLeaveGuard(null); window.removeEventListener('beforeunload', onUnload) }
  }, [dirty, question])
  return () => setLeaveGuard(null)
}

/** One message handed to the next page (e.g. the API's note after removing a machine). Read once. */
let flash: string | null = null
export const setFlash = (message: string | null) => { flash = message }
export const takeFlash = () => { const f = flash; flash = null; return f }
