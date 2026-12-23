import type { ProxyHostOpts, ProxyHostSpec } from './types'

export const SWITCHES: [keyof ProxyHostSpec, string, string][] = [
  ['ssl_forced', 'Force SSL', 'Redirect http to https. Needs a certificate.'],
  ['http2', 'HTTP/2', 'Needs a certificate.'],
  ['hsts', 'HSTS', 'Needs Force SSL.'],
  ['hsts_subdomains', 'HSTS for subdomains', 'Needs HSTS.'],
  ['block_exploits', 'Block common exploits', ''],
  ['websockets', 'WebSocket support', ''],
  ['caching', 'Cache assets', ''],
]
/** A proxy host nobody has said anything about yet. */
export const blankHost = (): ProxyHostSpec => ({
  domains: [], scheme: 'http', forward_host: null, vm: null, forward_port: 80, certificate: null, ssl_forced: false, http2: false,
  hsts: false, hsts_subdomains: false, block_exploits: false, websockets: false, caching: false, access_list: null, advanced_config: '', enabled: true,
})
/** What a step says about its host: without the settings that have their default. */
export function hostOptions(h: ProxyHostSpec): ProxyHostOpts {
  const blank = blankHost() as Record<string, unknown>
  return Object.fromEntries(Object.entries(h).filter(([k, v]) => k in blank && (k === 'domains' || k === 'forward_port' || (v !== blank[k] && v !== null)))) as ProxyHostOpts
}
/** Whether a proxy could take it: domains, a target and a port. */
export const hostReady = (h: ProxyHostOpts) => (h.domains ?? []).length > 0 && !!(h.vm || h.forward_host?.trim()) && h.forward_port >= 1 && h.forward_port <= 65535
/** The identity of a proxy host: its domains. */
export const keyOf = (domains: string[]) => [...new Set(domains.map((d) => d.trim().toLowerCase()).filter(Boolean))].sort().join(',')
export const certLabel = (c: string | null | undefined) => (!c ? '—' : c.startsWith('npm:') ? `on the proxy: ${c.slice(4)}` : c)
