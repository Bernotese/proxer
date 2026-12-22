import type { Subnet, SubnetOut } from './types'

const num = (ip: string) => {
  const parts = ip.split('.').map(Number)
  return parts.length === 4 && parts.every((p) => Number.isInteger(p) && p >= 0 && p <= 255) ? parts.reduce((n, p) => n * 256 + p, 0) : null
}

/** Whether an address (with or without its prefix length) lies in a network like 192.168.1.0/24. */
export function inSubnet(address: string | null | undefined, cidr: string): boolean {
  const [base, prefix] = cidr.split('/')
  const [ip, net] = [num((address ?? '').split('/')[0]), num(base)]
  const size = 2 ** (32 - Number(prefix))
  return ip !== null && net !== null && Math.floor(ip / size) === Math.floor(net / size)
}

/** The subnet an address belongs to: nothing stores it, the address says it. */
export const subnetOf = <T extends Pick<Subnet, 'cidr'>>(address: string | null | undefined, subnets: T[]): T | undefined =>
  subnets.find((s) => inSubnet(address, s.cidr))

/** What each kind of use is called on the page. */
export const USE_LABEL: Record<string, string> = {
  gateway: 'gateway', reserved: 'reserved', machine: 'machine', host: 'physical host', proxmox: 'on Proxmox, not in Proxer',
  node: 'Proxmox node', seen: 'machine', service: 'service', answers: 'found by the scan',
}

/** First and last address of "192.168.1.50-192.168.1.99", of the short form "192.168.1.50-99" or of a single one. */
function span(text: string): [number, number] | null {
  const [a, b] = text.split('-').map((x) => x.trim())
  const first = num(a), last = b === undefined ? first : num(/^\d+$/.test(b) ? a.replace(/\d+$/, b) : b)
  return first === null || last === null || last < first ? null : [first, last]
}

export type MapPart = { left: number; width: number; kind: 'assigns' | 'dhcp' | 'used' | 'reserved' | 'unknown' | 'problem'; title: string }

/** The network as one bar: where its ranges and the addresses in use lie, in percent of its width. Areas first, addresses on top. */
export function mapOf(s: Pick<SubnetOut, 'cidr' | 'ranges' | 'dhcp' | 'reserved' | 'addresses'>): { parts: MapPart[]; ticks: string[] } {
  const [base, prefix] = s.cidr.split('/')
  const start = num(base), size = 2 ** (32 - Number(prefix))
  if (start === null || !(size > 1)) return { parts: [], ticks: [] }
  const part = (r: [number, number] | null, kind: MapPart['kind'], title: string): MapPart[] =>
    (r ? [{ left: ((r[0] - start) / size) * 100, width: ((r[1] - r[0] + 1) / size) * 100, kind, title }] : [])
  const parts = [
    ...s.ranges.flatMap((r) => part(span(r), 'assigns', `Proxer assigns ${r}`)),
    ...s.dhcp.flatMap((r) => part(span(r), 'dhcp', `DHCP ${r}`)),
    ...s.reserved.filter((r) => r.address.includes('-')).flatMap((r) => part(span(r.address), 'reserved', `${r.address}: ${r.note || 'reserved'}`)),
    ...s.addresses.flatMap((a) => part(span(a.address), a.problem ? 'problem' : a.uses.some((u) => u.kind === 'answers') ? 'unknown' : a.uses.every((u) => u.kind === 'reserved') ? 'reserved' : 'used',
      `${a.address}: ${a.uses.map((u) => u.name).join(', ')}${a.problem ? ` (${a.problem})` : ''}`)),
  ]
  const label = (n: number) => { const ip = start + Math.min(size - 1, Math.round(n)); return size > 256 ? `.${Math.floor(ip / 256) % 256}.${ip % 256}` : `.${ip % 256}` }
  return { parts, ticks: [0, 0.25, 0.5, 0.75, 1].map((f) => label(f * size)) }
}
