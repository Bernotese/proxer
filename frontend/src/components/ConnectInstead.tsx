import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { useRole } from '../me'
import type { IntegrationType } from '../types'

/**
 * For software of the hub that Proxer can also connect: the type of the connection, or undefined. The types themselves say
 * what installs them (`hub_modules`, `hub_app_sets`), so an entry that comes to the hub later is found by its ID.
 */
export function useConnectable(): (kind: 'module' | 'app-set', id: string) => IntegrationType | undefined {
  const { canWrite, limited } = useRole()
  const may = canWrite && !limited
  const [types, setTypes] = useState(() => seen<IntegrationType[]>('/api/integrations/types') ?? [])
  useEffect(() => {
    let gone = false
    // a help only: without it the page is as it was
    if (may) api.integrationTypes().then((t) => { if (!gone && Array.isArray(t)) setTypes(t) }).catch(() => {})
    return () => { gone = true }
  }, [may])
  return (kind, id) => may ? types.find((t) => (kind === 'module' ? t.hub_modules : t.hub_app_sets)?.includes(id)) : undefined
}

/** "Already running? Connect it": the other way to software that can be installed here. */
export function ConnectInstead({ type }: { type: IntegrationType | undefined }) {
  if (!type) return null
  return <span className="muted small connect-instead">Already running? <a className="accent" href={`#/integrations/new/${type.type}`} aria-label={`${type.label} is already running: connect it`}>Connect it</a></span>
}
