import { useEffect, useState } from 'react'
import { onWrite, seen } from './answers'
import { api } from './api'
import type { Feature, Need, NeedsReport } from './types'

/**
 * What the functions of Proxer need (GET /api/needs), asked again after every write and when `after` changes.
 * null: not known yet. `error`: it could not be read.
 */
export function useNeeds(after?: unknown): { features: Feature[] | null; error: string | null } {
  const [features, setFeatures] = useState(() => seen<NeedsReport>('/api/needs')?.features ?? null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let asked = 0  // only the newest question counts
    const ask = () => {
      const mine = ++asked
      api.needs().then((r) => { if (mine === asked) { setFeatures(r.features); setError(null) } }).catch((e) => { if (mine === asked) setError((e as Error).message) })
    }
    ask()
    const off = onWrite(ask)
    return () => { asked = -1; off() }
  }, [after])
  return { features, error }
}

/** The first thing without which the function does not work, as far as Proxer knows. */
export const blocker = (f: Feature | undefined): Need | undefined => f?.needs.find((n) => n.required && n.state === 'missing')

export const missing = (f: Feature) => f.needs.filter((n) => n.state === 'missing')
