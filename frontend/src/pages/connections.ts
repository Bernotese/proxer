import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Tone } from '../components/ui'
import type { Integration, IntegrationDetail, IntegrationOut } from '../types'
import { ago } from './jobUtils'

const WORDS: Record<string, string> = {
  auth: 'refuses the credentials', permission: 'refuses access', connect: 'does not answer', timeout: 'does not answer',
  tls: 'has a certificate that is not trusted', config: 'cannot be asked',
}
/** What is wrong with a service, after its name. */
export const problemWord = (kind: string | null) => WORDS[kind ?? ''] ?? 'answers with an error'

/**
 * The lamp of a connection and its word. A state that is too old says nothing about now, so it never reads as reachable.
 * `why`: what the service (or the way to it) said, when something is wrong.
 */
export function connectionState(i: Pick<IntegrationOut, 'enabled' | 'health'>): { tone: Tone | 'none'; text: string; why?: string } {
  const h = i.health
  if (!i.enabled) return { tone: 'off', text: 'disabled' }
  if (!h) return { tone: 'none', text: 'not checked yet' }
  if (h.stale && h.state !== 'down') return { tone: 'none', text: `not known, last asked ${ago(h.checked)}` }
  if (h.state === 'ok') return { tone: 'ok', text: 'reachable' }
  if (h.state === 'unknown') return { tone: 'none', text: 'not known yet', why: h.message }
  return h.state === 'down' ? { tone: 'bad', text: problemWord(h.kind), why: h.message }
    : { tone: 'warn', text: `${problemWord(h.kind)}, is asked again`, why: h.message }
}

/** The connection as its file has it, without what the API adds to it. Saving needs exactly this. */
export function connOf(d: IntegrationDetail): Integration {
  const { label: _l, capabilities: _c, status: _s, health: _h, alerts: _a, alerts_error: _e, uses: _u, deployed: _dp, dns_counts: _n, dns_checked: _k, proxy_counts: _pn, proxy_checked: _pk, nas_counts: _nn, nas_checked: _nk, pbs_counts: _bn, pbs_checked: _bk, dns: _d, owned: _o, desired: _w, notes: _t, machines_job: _m, ...conn } = d
  return conn
}

const POLL_MS = 30000
/** The state of the connections again and again while a page is open. What else the page shows, and what is typed, stays. */
export function useHealth(apply: (fresh: Map<string, Pick<IntegrationOut, 'health' | 'alerts' | 'alerts_error' | 'deployed'>>) => void) {
  const now = useRef(apply)
  useEffect(() => { now.current = apply })
  useEffect(() => {
    const t = window.setInterval(() => {
      if (document.hidden) return
      // it failed: what is shown carries its time, and the next try is soon
      api.integrations().then((r) => now.current(new Map(r.integrations.map(({ id, health, alerts, alerts_error, deployed }) => [id, { health, alerts, alerts_error, deployed }])))).catch(() => {})
    }, POLL_MS)
    return () => window.clearInterval(t)
  }, [])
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
  useHealth((fresh) => setList((l) => l && l.map((x) => ({ ...x, ...fresh.get(x.id) }))))
  const replace = useCallback((d: IntegrationDetail) => setList((l) => l && l.map((x) => (x.id === d.id ? d : x))), [])
  return { list, error, setError, replace }
}
