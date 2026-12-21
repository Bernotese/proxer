import type { Subnet } from './types'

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
