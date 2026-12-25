import { useEffect, useState } from 'react'
import { seen } from './answers'
import { api } from './api'
import type { Feature, Need, NeedsReport } from './types'

/** What the functions of Proxer need (GET /api/needs). null: not known yet. `error`: it could not be read. */
export function useNeeds(): { features: Feature[] | null; error: string | null } {
  const [features, setFeatures] = useState(() => seen<NeedsReport>('/api/needs')?.features ?? null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let gone = false
    api.needs().then((r) => { if (!gone) { setFeatures(r.features); setError(null) } }).catch((e) => { if (!gone) setError((e as Error).message) })
    return () => { gone = true }
  }, [])
  return { features, error }
}

/** The first thing without which the function does not work, as far as Proxer knows. */
export const blocker = (f: Feature | undefined): Need | undefined => f?.needs.find((n) => n.required && n.state === 'missing')

export const missing = (f: Feature) => f.needs.filter((n) => n.state === 'missing')
