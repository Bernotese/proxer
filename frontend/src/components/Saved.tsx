import { useEffect, useState } from 'react'
import { Led } from './ui'

let host: ((text: string) => void) | null = null

/**
 * Says "Saved" for a moment, at the lower edge. For what is saved the moment it is chosen (a role, a switch): there
 * is no button whose label could say so. A form with a save button says it there instead.
 */
export function saved(text = 'Saved') { host?.(text) }

/** Mounted once by the shell. */
export function SavedHost() {
  const [note, setNote] = useState<{ text: string; n: number } | null>(null)
  useEffect(() => {
    host = (text) => setNote((cur) => ({ text, n: (cur?.n ?? 0) + 1 }))
    return () => { host = null }
  }, [])
  useEffect(() => {
    if (!note) return
    const t = window.setTimeout(() => setNote(null), 2500)
    return () => window.clearTimeout(t)
  }, [note])
  return <div className="saved-note" role="status" aria-live="polite">{note && <span key={note.n}><Led tone="ok" />{note.text}</span>}</div>
}
