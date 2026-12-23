import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Integration, IntegrationDetail } from '../types'

/** The connection as its file has it, without what the API adds to it. Saving needs exactly this. */
export function connOf(d: IntegrationDetail): Integration {
  const { label: _l, capabilities: _c, status: _s, dns_counts: _n, dns_checked: _k, proxy_counts: _pn, proxy_checked: _pk, nas_counts: _nn, nas_checked: _nk, pbs_counts: _bn, pbs_checked: _bk, dns: _d, owned: _o, desired: _w, notes: _t, machines_job: _m, ...conn } = d
  return conn
}

/** Every connection that can do one thing (dns, proxy, nas), with its details. One that does not answer does not hold back the others. */
export function useConnections(capability: string) {
  const [list, setList] = useState<IntegrationDetail[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let gone = false
    api.integrations().then(async ({ integrations }) => {
      const all = await Promise.allSettled(integrations.filter((i) => i.capabilities.includes(capability)).map((i) => api.integration(i.id)))
      if (gone) return
      const failed = all.find((r) => r.status === 'rejected')
      if (failed) setError((failed.reason as Error).message)
      setList(all.flatMap((r) => (r.status === 'fulfilled' ? [r.value] : [])))
    }).catch((e) => { if (!gone) setError((e as Error).message) })
    return () => { gone = true }
  }, [capability])
  const replace = useCallback((d: IntegrationDetail) => setList((l) => l && l.map((x) => (x.id === d.id ? d : x))), [])
  return { list, error, setError, replace }
}
