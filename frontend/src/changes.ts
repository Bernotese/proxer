/**
 * A changed setting in words: what it is called and how its old and its new value read. The one place for both; the
 * looks are in components/FieldDiff.tsx. A field that is not known here keeps its own name.
 */
import { SWITCHES } from './proxyHosts'

const LABELS: Record<string, string> = {
  // machines: the name in the spec and, where it is another one, the name of the setting on Proxmox
  name: 'Name', description: 'Description', cores: 'CPU cores', memory_mb: 'Memory', memory: 'Memory', 'disk.size_gb': 'Disk', disk_gb: 'Disk',
  image: 'Image', node: 'Node', storage: 'Storage', 'disk.storage': 'Storage', user: 'Login', ciuser: 'Login', ssh_keys: 'SSH keys', sshkeys: 'SSH keys',
  tags: 'Tags', on_boot: 'Start on boot', onboot: 'Start on boot', started: 'Power', 'container.swap_mb': 'Swap', swap: 'Swap',
  'container.nesting': 'Nesting', nesting: 'Nesting',
  // NAS
  comment: 'Comment', compression: 'Compression', quota_gib: 'Quota', size_gib: 'Size', hosts: 'Clients', networks: 'Networks', readonly: 'Read only',
  access: 'Rights of the clients', map_user: 'User on the NAS', map_group: 'Group on the NAS', enabled: 'Enabled', path: 'Path', browsable: 'Listed when people browse',
  // proxy
  domains: 'Domain names', scheme: 'Scheme', forward_host: 'Host', forward_port: 'Port', certificate: 'Certificate', access_list: 'Access list',
  advanced_config: 'Advanced configuration', ...Object.fromEntries(SWITCHES.map(([id, label]) => [id, label])),
}
const own = (o: Record<string, string>, k: string): string | undefined => (Object.hasOwn(o, k) ? o[k] : undefined)
const UNIT: Record<string, 'MB' | 'GB' | 'GiB'> = {
  memory_mb: 'MB', memory: 'MB', 'container.swap_mb': 'MB', swap: 'MB', 'disk.size_gb': 'GB', disk_gb: 'GB', quota_gib: 'GiB', size_gib: 'GiB',
}
const WORDS: Record<string, Record<string, string>> = { access: { squash: 'Normal', root: 'Root stays root', all: 'Everyone acts as one user' } }
/** What an empty list means where it does not just mean nothing: a share without a limit to its clients. */
const EMPTY: Record<string, string> = { hosts: 'everyone', networks: 'everyone' }
/** The parts of a network card as Proxmox writes them: "bridge=vmbr0,tag=20" and "ip=10.0.0.5/24,gw=10.0.0.1". */
const CARD: Record<string, string> = { bridge: 'Bridge', tag: 'VLAN', firewall: 'Firewall', macaddr: 'MAC address', ip: 'Address', gw: 'Gateway' }

/** What a field is called: "memory_mb" -> "Memory", "networks[0]" -> "Network card 1". */
export function fieldLabel(field: string): string {
  let m: RegExpExecArray | null
  if ((m = /^networks\[(\d+)\]/.exec(field))) return `Network card ${Number(m[1]) + 1}`
  if ((m = /^(?:net|ipconfig)(\d+)$/.exec(field))) return `Network card ${Number(m[1]) + 1}`
  if ((m = /^disks\[(\d+)\]/.exec(field))) return `Data disk ${Number(m[1]) + 1}`
  if ((m = /^disk(\d+)_gb$/.exec(field))) return `Data disk ${m[1]}`
  if ((m = /^container\.volumes\[(.+)\]/.exec(field)) || (m = /^volume:(.+)$/.exec(field))) return `Volume ${m[1]}`
  return own(LABELS, field) ?? field
}

/** The same inside a sentence: "memory", but still "SSH keys". */
export const fieldWord = (field: string) => fieldLabel(field).replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase())

const unitOf = (field: string) => UNIT[field] ?? (/^(disks\[\d+\]|container\.volumes\[.+\])\.size_gb$|^disk\d+_gb$|^volume:/.test(field) ? 'GB' : undefined)
/** Settings that are a thing of their own: without a value it is not there, so it is added or removed. */
const isThing = (field: string) => /^(networks\[|net\d|ipconfig\d|disks\[|disk\d+_gb|container\.volumes\[|volume:)/.test(field)
/** The server masks secrets; should one ever come along under a telling name, it still does not get onto the page. */
const SECRET = /pass(word|wd|phrase)|secret|token|private_?key|api_?key|credential/i

const isEmpty = (v: unknown) => v === null || v === undefined || v === '' || (Array.isArray(v) && !v.length) || (typeof v === 'object' && !Array.isArray(v) && !Object.keys(v as object).length)
const isObject = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
export const NOT_SET = 'not set'

/** A public key by its kind, its end and its comment: the middle says nothing to a person. */
const shortKey = (key: string) => {
  const m = /^(ssh-\S+|ecdsa-\S+|sk-\S+)\s+(\S+)\s*(.*)$/.exec(key.trim())
  return m ? `${m[3] ? `${m[3]} ` : ''}(${m[1]} …${m[2].slice(-8)})` : key
}

/** Any value as text, without JSON: "On", "not set", "port: 80, host: web". */
function plain(field: string, v: unknown): string {
  if (isEmpty(v)) return NOT_SET
  if (v === true) return 'On'
  if (v === false) return 'Off'
  if (Array.isArray(v)) return v.map((x) => plain(field, x)).join(', ')
  if (isObject(v)) return entriesOf(field, v).join(', ')
  if (typeof v === 'string' && SECRET.test(field)) return 'hidden'
  if (field === 'ssh_keys' || field === 'sshkeys') return shortKey(String(v))
  if (field === 'cores' && v === 0) return 'no limit'
  return own(WORDS[field] ?? {}, String(v)) ?? String(v)
}
/** A list or an object as its entries. */
const entriesOf = (field: string, v: unknown): string[] =>
  isEmpty(v) ? [] : Array.isArray(v) ? v.map((x) => plain(field, x)) : isObject(v) ? Object.entries(v).map(([k, x]) => `${k}: ${isObject(x) ? `(${plain(k, x)})` : plain(k, x)}`) : [plain(field, v)]

/** Two sizes in one unit when that loses nothing: 2048 and 8192 MB are 2 and 8 GB, 2047 and 2048 stay MB. */
export function sizes(unit: 'MB' | 'GB' | 'GiB', values: unknown[]): string[] {
  const num = values.filter((v): v is number => typeof v === 'number')
  const exact = (n: number) => n % 1024 === 0 || (n * 100) % 1024 === 0
  const inGb = unit === 'MB' && num.some((n) => n >= 1024) && num.every((n) => n < 1024 || exact(n))
  return values.map((v) => (isEmpty(v) ? NOT_SET : typeof v !== 'number' ? String(v) : inGb && v >= 1024 ? `${v / 1024} GB` : `${v} ${unit}`))
}

/** What a part of a change is: a value that became another, a thing that comes or goes, or the entries of a list. */
export type Part =
  | { kind: 'changed'; from: string; to: string; name?: string }
  | { kind: 'added'; value: string }
  | { kind: 'removed'; value: string }
  | { kind: 'list'; added: string[]; removed: string[]; same: number; note: string }
  | { kind: 'text'; from: string; to: string }  // long or with several lines: compared line by line

const kv = (s: string) => Object.fromEntries(s.split(',').filter(Boolean).map((p) => { const i = p.indexOf('='); return i < 0 ? [p, ''] : [p.slice(0, i), p.slice(i + 1)] }))
const cardValue = (k: string, v: string | undefined) =>
  v === undefined || v === '' ? NOT_SET : k === 'firewall' ? (v === '0' ? 'Off' : 'On') : k === 'ip' && v === 'dhcp' ? 'DHCP' : k === 'ip' && v === 'manual' ? 'none' : v
const isCard = (v: unknown): v is string => typeof v === 'string' && /^(bridge|ip|virtio|name|model)=/.test(v)

/** A network card part by part; only what differs. Firewall and MAC address count only when the spec says something about them. */
function cardParts(from: unknown, to: unknown): Part[] | null {
  if (!(isCard(from) || isCard(to)) || !(isCard(from) || isEmpty(from)) || !(isCard(to) || isEmpty(to))) return null
  const a = isCard(from) ? kv(from) : {}, b = isCard(to) ? kv(to) : {}
  const words = (o: Record<string, string>) => Object.entries(o).map(([k, v]) => `${CARD[k] ?? k} ${cardValue(k, v)}`).join(', ')
  if (isEmpty(from)) return [{ kind: 'added', value: words(b) }]
  if (isEmpty(to)) return [{ kind: 'removed', value: words(a) }]
  const open = (k: string) => (k === 'firewall' || k === 'macaddr') && !(k in b)
  const same = (k: string) => (k === 'macaddr' ? a[k]?.toUpperCase() === b[k]?.toUpperCase() : a[k] === b[k])
  const parts = [...new Set([...Object.keys(a), ...Object.keys(b)])].filter((k) => !open(k) && !same(k))
    .map((k): Part => ({ kind: 'changed', name: CARD[k] ?? k, from: cardValue(k, a[k]), to: cardValue(k, b[k]) }))
  return parts.length ? parts : null
}

/** What is in `b` and not in `a`; an entry that is there twice counts twice. */
function without(b: string[], a: string[]): string[] {
  const left = [...a]
  return b.filter((x) => { const i = left.indexOf(x); if (i < 0) return true; left.splice(i, 1); return false })
}

/** What became of one field. `field`: its name in the spec or on Proxmox, for its unit and its words. */
export function partsOfChange(field: string, from: unknown, to: unknown): Part[] {
  const card = /^(networks\[|net\d|ipconfig\d)/.test(field) ? cardParts(from, to) : null
  if (card) return card
  const unit = unitOf(field)
  const [a, b] = unit ? sizes(unit, [from, to]) : [plain(field, from), plain(field, to)]
  if (isThing(field) && isEmpty(from) !== isEmpty(to)) return [isEmpty(from) ? { kind: 'added', value: b } : { kind: 'removed', value: a }]
  if ((Array.isArray(from) || isObject(from) || isEmpty(from)) && (Array.isArray(to) || isObject(to) || isEmpty(to)) && !(isEmpty(from) && isEmpty(to))) {
    const old = entriesOf(field, from), now = entriesOf(field, to)
    const added = without(now, old), removed = without(old, now)
    if (added.length || removed.length) return [{ kind: 'list', added, removed, same: now.length - added.length, note: !now.length ? `now ${EMPTY[field] ?? 'empty'}` : !old.length && EMPTY[field] ? `before: ${EMPTY[field]}` : '' }]
  }
  if (typeof from === 'string' && typeof to === 'string' && !SECRET.test(field) && (`${a}${b}`.includes('\n') || Math.max(a.length, b.length) > 100)) return [{ kind: 'text', from: a, to: b }]
  return [{ kind: 'changed', from: a, to: b }]
}

/** "2 GB" and "8 GB" share their unit, so it is said once: "2 → 8 GB". */
export function shared(from: string, to: string): [string, string] {
  const m = /^([\d.]+) (MB|GB|GiB)$/.exec(from)
  return m && to.endsWith(` ${m[2]}`) ? [m[1], to] : [from, to]
}

/** One change as plain text, for dialogs and short lines: "2 → 8 GB", "Bridge vmbr1 → vmbr0", "+ web, − old". */
export function changeValue(field: string, from: unknown, to: unknown): string {
  return partsOfChange(field, from, to).map((p) => {
    if (p.kind === 'list') return [...p.removed.map((x) => `− ${x}`), ...p.added.map((x) => `+ ${x}`), ...(p.note ? [p.note] : [])].join(', ')
    if (p.kind === 'added' || p.kind === 'removed') return `${p.kind} (${p.value})`
    return (p.kind === 'changed' && p.name ? `${p.name} ` : '') + shared(p.from, p.to).join(' → ')
  }).join(', ')
}
