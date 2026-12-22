import { useSyncExternalStore } from 'react'

/** What became of the git commit of the last save: every route that saves to the workspace says so in
 *  the answer's `X-Proxer-Commit` header (the commit's short hash, `unchanged` or `pending`). */
export interface SaveResult {
  /** Short hash of the commit that holds the change; null when nothing differed or the commit is pending. */
  commit: string | null
  /** Saved in the workspace, but git could not commit it yet. */
  pending: boolean
}

export const COMMIT_HEADER = 'X-Proxer-Commit'
let last: SaveResult | null = null
const listeners = new Set<() => void>()

const savedListeners = new Set<() => void>()
/** Called after every save to the workspace, whatever became of its commit. */
export const onSave = (l: () => void) => { savedListeners.add(l); return () => { savedListeners.delete(l) } }

export function setLastSave(result: SaveResult | null) {
  last = result
  for (const l of listeners) l()
}

/** Called by the API layer with the headers of every answer; one without the header changes nothing. */
export function noteSave(headers: Headers) {
  const v = headers.get(COMMIT_HEADER)
  if (v === null) return
  setLastSave({ commit: v === 'pending' || v === 'unchanged' ? null : v, pending: v === 'pending' })
  for (const l of savedListeners) l()
}

const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }
/** The result of the last save in this tab (null before the first one). */
export const lastSave = () => last
export const useLastSave = () => useSyncExternalStore(subscribe, lastSave)

/** The label of a save button once the save is done: "Saved" only when it is also committed. */
export const savedLabel = (pending: boolean | undefined) => (pending ? 'Saved locally' : 'Saved ✓')
