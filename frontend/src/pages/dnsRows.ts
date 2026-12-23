import type { DnsItem, DnsRecordSpec, DnsStatus, IntegrationDetail } from '../types'

export type DnsRowStatus = DnsStatus | 'unchecked'
/** One line of the DNS page. `index`: its place in the connection's own records, -1 when it comes from elsewhere. */
export type DnsRow = {
  key: string; name: string; type: string; status: DnsRowStatus; want: string | null; ttl: number | null; have: string | null
  source: string | null; job: string | null; index: number; item: DnsItem | null; note: string
}
export type DnsType = 'A' | 'AAAA' | 'CNAME'
/** The type of a record with this value. */
export const typeFor = (value: string): DnsType => (value.includes(':') ? 'AAAA' : /^[\d.]+$/.test(value.trim()) ? 'A' : 'CNAME')
export const DNS_ORDER: DnsRowStatus[] = ['conflict', 'create', 'update', 'delete', 'unchecked', 'ok', 'foreign']

const norm = (s: string) => s.trim().toLowerCase().replace(/\.$/, '')
/** A name as it is in the zone: "@" is the zone itself, a name outside the zone is relative to it. */
export function fullName(name: string, zone: string): string {
  const [n, z] = [norm(name), norm(zone)]
  return n === '@' ? z : n === z || n.endsWith(`.${z}`) ? n : `${n}.${z}`
}

/**
 * What is wanted now, each with what the last check found, and then what that check found besides. A record that was added or
 * changed since is "unchecked": the state of the last check would be about another value.
 */
export function dnsRows(d: IntegrationDetail): DnsRow[] {
  const zone = String(d.config.zone ?? '')
  const own = (d.config.records as DnsRecordSpec[] | undefined) ?? []
  const items = d.dns?.items ?? []
  const found = new Map(items.filter((i) => i.status !== 'delete' && i.status !== 'foreign').map((i) => [`${i.name}/${i.type}`, i]))
  const desired = new Map(d.desired.map((w) => [`${w.name}/${w.type}`, w]))
  const rows: DnsRow[] = []
  const add = (key: string, name: string, type: string, want: string, ttl: number | null, source: string, index: number, note: string, job: string | null = null) => {
    const item = found.get(key)
    const same = !!item && norm(item.want ?? '') === norm(want) && (item.want_ttl ?? null) === ttl && !note
    rows.push({ key: `${key}/${index}`, name, type, status: same ? item.status : 'unchecked', want, ttl, have: item?.have ?? null, source, job, index, item: same ? item : null, note: note || (same ? item.note : '') })
  }
  const listed = new Set<string>()
  own.forEach((r, index) => {
    const name = fullName(r.name, zone), key = `${name}/${r.type}`
    const w = desired.get(key)
    // two entries for one name: the first one counts, the server says why the other is left out
    const mine = w?.source === 'record' && !w.job && !listed.has(key)
    if (mine) listed.add(key)
    const why = mine ? '' : d.notes.find((n) => n.name === name)?.note ?? 'left out'
    add(key, name, r.type, mine ? w.value : r.value, (mine ? w.ttl : r.ttl) ?? null, 'record', index, why)
  })
  for (const [key, w] of desired) if (!listed.has(key)) add(key, w.name, w.type, w.value, w.ttl ?? null, w.source, -1, '', w.job ?? null)
  for (const i of items) {
    const wanted = desired.has(`${i.name}/${i.type}`)
    if (i.status === 'foreign' || i.status === 'delete' ? wanted && i.status === 'delete' : wanted || !i.owned) continue
    // Proxer's own, but wanted no longer: the next apply removes it, whatever the last check called it
    rows.push({ key: `${i.name}/${i.type}/${i.status}/${i.have}`, name: i.name, type: i.have_type ?? i.type, status: i.status === 'foreign' ? 'foreign' : 'delete', want: null, ttl: null, have: i.have, source: i.source, job: null, index: -1, item: i, note: i.note })
  }
  return rows.sort((a, b) => DNS_ORDER.indexOf(a.status) - DNS_ORDER.indexOf(b.status) || a.name.localeCompare(b.name))
}

/** Which names point at an address, over all connections: for the list of addresses. */
export function namesByAddress(list: IntegrationDetail[]): Map<string, string[]> {
  const out = new Map<string, string[]>()
  for (const d of list) if (d.enabled) for (const w of d.desired) {
    const names = out.get(w.value) ?? []
    if (w.type !== 'CNAME' && !names.includes(w.name)) out.set(w.value, [...names, w.name])
  }
  return out
}
