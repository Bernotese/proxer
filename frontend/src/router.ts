import { useEffect, useState } from 'react'

const decode = (s: string) => { try { return decodeURIComponent(s) } catch { return s } }
const parse = () => window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decode)

/** Set while an editor has unsaved changes (see useDirtyGuard): the question asked before leaving the page. */
let leaveGuard: string | null = null
export const setLeaveGuard = (question: string | null) => { leaveGuard = question }

export function useRoute(): string[] {
  const [route, setRoute] = useState(parse)
  useEffect(() => {
    let current = window.location.hash
    const on = () => {
      if (window.location.hash === current) return
      if (leaveGuard && !window.confirm(leaveGuard)) {
        // stay: put the old address back without another hashchange, the page keeps its state
        window.history.replaceState(null, '', current || '#/')
        return
      }
      leaveGuard = null
      current = window.location.hash
      setRoute(parse())
    }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}

export const go = (path: string) => { window.location.hash = path }

/**
 * Guards a form with unsaved changes: asks before the hash route changes and before the tab closes.
 * Returns `leave`, to call right before a navigation the form itself starts after saving.
 */
export function useDirtyGuard(dirty: boolean, question = 'You have unsaved changes. Leave without saving?') {
  useEffect(() => {
    if (!dirty) return
    setLeaveGuard(question)
    const onUnload = (e: BeforeUnloadEvent) => { e.preventDefault() }
    window.addEventListener('beforeunload', onUnload)
    return () => { setLeaveGuard(null); window.removeEventListener('beforeunload', onUnload) }
  }, [dirty, question])
  return () => setLeaveGuard(null)
}

/** One message handed to the next page (e.g. the API's note after removing a machine). Read once. */
let flash: string | null = null
export const setFlash = (message: string | null) => { flash = message }
export const takeFlash = () => { const f = flash; flash = null; return f }
