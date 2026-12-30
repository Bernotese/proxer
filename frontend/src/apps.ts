import type { Tone } from './components/ui'
import { stateLook } from './states'
import type { AddressItem, AppAddress, AppOffers, AppOut, AppPreview, AppState as OwnState, BackupMachine, BackupOverview, ServiceMachine, StatusReport } from './types'
import { backupText } from './pages/machineItems'
import { stampOf } from './time'

export const appHref = (id: string) => `#/apps/${encodeURIComponent(id)}`
/** The name of the check that goes through the proxy (engine/publish.py). */
export const ADDRESS_CHECK = 'Address'
const clock = (t: number) => (Date.now() / 1000 - t < 72000 ? new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : stampOf(t))

export type AppState = { tone: Tone | 'none'; text: string; detail?: string }
/** How an app is, in the words of the UI. What is happening right now comes first, then what keeps it from working. */
export function appState(a: AppOut): AppState {
  const run = a.last_run
  if (run?.waiting) return { tone: 'off', text: run.action === 'app-remove' ? 'removal waits for another run' : 'installation waits for another run' }
  if (run && (run.status === 'running' || run.status === 'queued')) return { tone: 'busy', text: run.action === 'app-remove' ? 'being removed' : 'being installed' }
  if (a.problem) return { tone: 'bad', text: 'does not work out', detail: a.problem }
  if (run?.status === 'failed' && run.action === 'app-remove') return { tone: 'bad', text: 'removal failed' }
  if (!a.running) return run?.status === 'failed' ? { tone: 'bad', text: 'installation failed' } : { tone: 'warn', text: 'not installed yet' }
  const down = a.checks.filter((c) => c.status === 'failed')
  if (down.length) {
    const since = down.map((c) => c.since).filter((s): s is number => !!s)
    return { tone: 'bad', text: `does not answer${since.length ? ` since ${clock(Math.min(...since))}` : ''}`, detail: down.map((c) => `${c.name}: ${c.reason || 'failed'}`).join('; ') }
  }
  if (a.status === 'ok') {
    const ms = a.checks.find((c) => c.type === 'http' && c.status === 'ok' && c.ms != null)?.ms
    return { tone: 'ok', text: ms != null ? `answers in ${ms} ms` : 'answers' }
  }
  return a.status === 'unknown' ? { tone: 'none', text: 'could not be asked' } : { tone: 'none', text: 'installed, nothing checks it' }
}

const RANK: Record<string, number> = { bad: 0, busy: 1, warn: 2, none: 3, off: 3, ok: 4 }
/**
 * What the pages say about an app: its one state (src/states.ts), and beside it whether it answers. `tone`: the worse of the two, for the
 * order and the counters. While the states are not known, only how it answers.
 */
export function appLook(a: AppOut, own?: OwnState): AppState & { sub?: AppState } {
  const now = appState(a)
  if (!own || now.tone === 'busy' || a.last_run?.waiting || a.problem) return now
  const { tone, text } = stateLook(own)
  if (!a.running) return { tone, text, detail: own.reason || undefined }
  // installed, and what the last run left behind is said by the state: beside it stands how it answers
  const sub = appState({ ...a, last_run: null })
  return { tone: RANK[sub.tone] < RANK[tone] ? sub.tone : tone, text, detail: own.reason || undefined, sub }
}

/** What was saved but is not on the machine yet: the version app-install would bring. */
export const waitingVersion = (a: AppOut) => (a.running && a.running !== a.app.version ? a.app.version : null)

/** The checks of an app with their history, as one machine for the bar of the last 24 hours. */
export function appChecks(a: AppOut, services: ServiceMachine[]): ServiceMachine {
  const machines = [...new Set(a.checks.map((c) => c.machine))]
  return { name: a.app.id, checked: null, error: null, waiting: [],
    checks: services.filter((s) => machines.includes(s.name)).flatMap((s) => s.checks.filter((c) => !c.source && a.modules.includes(c.module))) }
}

export type ChainNode = { kind: string; title: string; tone: Tone | 'none'; text: string; href?: string; hint?: string }
const ITEM: Record<string, [Tone | 'none', string]> = {
  ok: ['ok', 'as it should be'], create: ['warn', 'not there yet'], update: ['drift', 'differs'], conflict: ['bad', 'belongs to something else'], error: ['bad', 'cannot be read'],
}
const item = (i: AddressItem | null | undefined): [Tone | 'none', string] => (i ? ITEM[i.status] ?? ['none', i.status] : ['none', 'not looked at'])

/** The way a request takes to the app and what it rests on: address, proxy, app, database, machine, node, backup. */
export function chain(a: AppOut, x: { live: StatusReport | null; nodes: Record<string, boolean>; backups: BackupOverview | null; look: AppPreview['address'] | null; hosts: string[] }): ChainNode[] {
  const { app } = a, out: ChainNode[] = [], state = appState(a)
  const way = a.checks.find((c) => c.name === ADDRESS_CHECK)
  const others = a.checks.filter((c) => c !== way)
  if (app.address.name) {
    const [tone, text] = app.address.dns ? item(x.look?.dns) : ['none', 'no record from Proxer'] as [Tone | 'none', string]
    out.push({ kind: 'Address', title: app.address.name, tone, text, href: app.address.dns ? `#/dns/${encodeURIComponent(app.address.dns)}` : undefined })
  } else if (a.url) out.push({ kind: 'Address', title: a.url.replace(/^https?:\/\//, ''), tone: 'none', text: 'address of the machine' })
  if (app.address.proxy) {
    let [tone, text] = item(x.look?.proxy)
    // the check through the proxy says more than its settings; when the app itself is down, that is not the proxy's fault
    if (way?.status === 'ok') { tone = 'ok'; text = 'gets through' }
    else if (way?.status === 'failed' && !others.some((c) => c.status === 'failed')) { tone = 'bad'; text = 'does not get through' }
    out.push({ kind: 'Proxy', title: app.address.proxy, tone, text, hint: way?.reason, href: `#/proxy/${encodeURIComponent(app.address.proxy)}` })
  }
  const inside = others.length > 0 && others.every((c) => c.status === 'ok')
  out.push({ kind: 'App', title: a.name, tone: state.tone === 'bad' && a.running && inside ? 'ok' : state.tone, text: state.tone === 'bad' && a.running && inside ? 'answers on its machine' : state.text, hint: state.detail })
  const machine = (name: string, kind: string): ChainNode => {
    const st = x.live?.vms[name], host = x.hosts.includes(name)
    if (host) return { kind, title: name, tone: 'none', text: 'hardware', href: `#/hosts/${encodeURIComponent(name)}` }
    const up = st?.status === 'running'
    return { kind, title: name, tone: !x.live?.ok || !st ? 'none' : up ? 'ok' : 'bad', text: !x.live?.ok || !st ? 'not known' : !st.found ? 'not on Proxmox' : up ? 'running' : st.status ?? 'not known', href: `#/vms/${encodeURIComponent(name)}` }
  }
  const db = app.needs.database
  if (db?.machine && db.machine !== app.machine) out.push(machine(db.machine, 'Database'))
  out.push(machine(app.machine, 'Machine'))
  const node = x.live?.vms[app.machine]?.node
  if (node) out.push({ kind: 'Node', title: node, tone: node in x.nodes ? (x.nodes[node] ? 'ok' : 'bad') : 'none', text: node in x.nodes ? (x.nodes[node] ? 'online' : 'offline') : 'not known' })
  const b = x.backups?.machines.find((m) => m.name === app.machine), says = appBackup(b, x.backups)
  if (says.text) out.push({ kind: 'Backup', title: b?.last?.storage ?? 'none', tone: says.tone || 'ok', text: says.text.replace(/^backup /, ''), href: '#/backups' })
  return out
}
export const appBackup = (b: BackupMachine | undefined, all: BackupOverview | null) => backupText(b, all)

/** `paperless`, `paperless-2`, ...: the first id nobody has. */
export function freeId(base: string, taken: string[]): string {
  for (let i = 1; ; i++) {
    const tail = i > 1 ? `-${i}` : '', id = base.slice(0, 32 - tail.length).replace(/-+$/, '') + tail
    if (!taken.includes(id)) return id
  }
}

/** A folder of its own for the app below a mounted disk or share, so two apps never share one. */
export const mountPath = (offer: string, app: string) => (offer.startsWith('/') ? `${offer.replace(/\/$/, '')}/${app}` : offer)

/** What fits a DNS name: the connection with its zone, the proxy, and a certificate that is there before a new one. */
export function suggestAddress(a: AppAddress, o: NonNullable<AppOffers['address']>): AppAddress {
  const dns = o.dns.find((d) => !d.error)?.connection ?? '', proxy = o.proxy.find((p) => !p.error)?.connection ?? ''
  const cert = proxy ? o.certificates.find((c) => !c.proxy || c.proxy === proxy)?.certificate ?? (o.new_certificate.length ? 'new' : '') : ''
  return { ...a, dns, proxy, certificate: cert }
}
