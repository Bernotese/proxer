import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { proxmoxLinks } from '../proxmoxLinks'
import { Badge, type Tone } from './ui'
import type { StatusReport, VM, VMStatus } from '../types'

const POLL_MS = 5000

/** Polls live status from Proxmox. Pass a name to watch one VM only. */
export function useLiveStatus(name?: string) {
  const [report, setReport] = useState(() => (name ? null : seen<StatusReport>('/api/status')))
  useEffect(() => {
    let stop = false
    let timer: number | undefined
    const tick = () => {
      if (document.hidden) { timer = window.setTimeout(tick, POLL_MS); return }
      ;(name ? api.vmStatus(name) : api.status())
        .then((r) => { if (!stop) setReport(r) })
        .catch((e) => { if (!stop) setReport({ configured: true, ok: false, error: (e as Error).message, checked: Date.now() / 1000, vms: {} }) })
        .finally(() => { if (!stop) timer = window.setTimeout(tick, POLL_MS) })
    }
    tick()
    return () => { stop = true; window.clearTimeout(timer) }
  }, [name])
  return report
}

export const fmtBytes = (b: number) => {
  if (!b) return '0 B'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  const i = Math.min(u.length - 1, Math.floor(Math.log(b) / Math.log(1024)))
  const v = b / 1024 ** i
  return `${v.toFixed(v < 10 && i > 0 ? 1 : 0)} ${u[i]}`
}

export const fmtUptime = (s: number) => {
  if (!s) return '–'
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60)
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`
}

const pct = (part: number, whole: number) => (whole ? Math.min(100, Math.round((part / whole) * 100)) : 0)

/** One machine's state in the status language: LED tone + a short word, plus a hint when it differs from the spec. */
export function liveState(st: VMStatus | undefined, vm: VM, report: StatusReport | null): { tone: Tone | 'none'; text: string; hint?: string } {
  if (!report) return { tone: 'none', text: 'checking…' }
  if (!report.ok) return { tone: 'none', text: report.configured ? 'status unavailable' : 'no token' }
  if (!st) return { tone: 'none', text: 'checking…' }  // the answer is from before this machine was in Proxer
  if (!st.found) return { tone: 'none', text: 'not created' }
  if (st.lock) return { tone: 'busy', text: `${st.lock}…` }
  const s = st.status ?? 'unknown'
  const tone: Tone = s === 'running' ? 'ok' : s === 'paused' ? 'warn' : s === 'stopped' ? 'off' : 'bad'
  const differs = vm.started !== (s === 'running')
  // A running VM keeps its old size until it restarts, and nothing else would say so once the change is rolled out.
  const oldSize = s === 'running' && vm.type !== 'container' && !vm.imported && st.cpus > 0 && st.maxmem > 0
    && (st.cpus !== vm.cores || Math.abs(st.maxmem - vm.memory_mb * 1024 ** 2) > 1024 ** 2)
  return { tone: differs ? 'warn' : tone, text: s, hint: differs ? `should be ${vm.started ? 'running' : 'stopped'}`
    : oldSize ? `still with ${st.cpus} CPU, ${fmtBytes(st.maxmem)}` : undefined }
}

/** Running / stopped / not created, plus a hint when it differs from the spec. */
export function StateBadge({ st, vm, report }: { st?: VMStatus; vm: VM; report: StatusReport | null }) {
  const { tone, text, hint } = liveState(st, vm, report)
  return <Badge tone={tone === 'none' ? 'neutral' : tone}>{text}{hint ? ` · ${hint}` : ''}</Badge>
}

/** From here a disk or storage is almost full, as the space check has it (SPACE_LIMIT in models.py). */
export const DISK_FULL = 85

/** Amber above 80%. `hot` decides otherwise: false where a high value is normal (memory with a cache in it), for a disk its own limit. */
export function Meter({ label, value, text, title, hot = value > 80 }: { label: string; value: number; text: string; title?: string; hot?: boolean }) {
  return (
    <div className="meter" title={title ?? `${label}: ${text}`}>
      <div className="meter-head"><span className="muted">{label}</span><span>{text}</span></div>
      <div className="meter-track"><div className={`meter-fill${hot ? ' hot' : ''}`} style={{ transform: `translateX(${Math.min(100, value) - 100}%)` }} /></div>
    </div>
  )
}

/** For a VM Proxmox counts the guest's file cache as used: nearly full is the normal state there. */
const CACHE = ', with the file cache of the guest'

/** Compact CPU / memory meters for a machine card. */
export function MiniUsage({ st, vm }: { st?: VMStatus; vm: boolean }) {
  if (!st?.found || st.status !== 'running') return null
  return (
    <div className="meters">
      <Meter label="CPU" value={Math.round(st.cpu * 100)} text={`${Math.round(st.cpu * 100)}%`} title={`CPU: ${Math.round(st.cpu * 100)}% of ${st.cpus} vCPU`} />
      <Meter label="RAM" value={pct(st.mem, st.maxmem)} text={`${pct(st.mem, st.maxmem)}%`} hot={vm ? false : undefined} title={`RAM: ${fmtBytes(st.mem)} / ${fmtBytes(st.maxmem)}${vm ? CACHE : ''}`} />
    </div>
  )
}

/** Full live panel for the VM editor. `web`: where the machine or its image says its web interface is (http://{address}:8123); `proxmox`: the
 *  address of Proxmox from the settings, for the links to its own pages. */
export function LivePanel({ vm, report, web, address, proxmox }: { vm: VM; report: StatusReport | null; web?: string | null; address?: string | null; proxmox?: string }) {
  const st = report?.vms[vm.name]
  // the guest may have more addresses (bridges of its containers): only the one Proxer knows it by, or its only one
  const at = st?.status === 'running' && (address && (st.ipv4.includes(address) || st.ipv4.length === 0) ? address : st.ipv4.length === 1 && st.ipv4[0])
  const link = web && (!web.includes('{address}') ? web : at && web.replace('{address}', at))
  const links = proxmoxLinks(proxmox, st, vm)
  return (
    <div className="live">
      <div className="row between">
        <div className="row gap center">
          <strong>On Proxmox</strong>
          <StateBadge st={st} vm={vm} report={report} />
        </div>
        {report?.ok && <span className="muted small">updated {new Date(report.checked * 1000).toLocaleTimeString()}</span>}
      </div>
      {report && !report.ok && <p className="muted small">{report.error}</p>}
      {report?.ok && st && !st.found && (
        <p className="muted small">No {vm.type === 'container' ? 'container' : 'VM'} {vm.vmid ? `with ID ${vm.vmid}` : `named ${vm.name}`} on Proxmox yet. Roll it out to create it.</p>
      )}
      {st?.found && (
        <>
          <div className="live-facts">
            <span><span className="muted">{vm.type === 'container' ? 'Container ID' : 'VM ID'}</span> {st.vmid}</span>
            <span><span className="muted">Node</span> {st.node}</span>
            <span><span className="muted">Uptime</span> {fmtUptime(st.uptime)}</span>
            <span><span className="muted">IP</span> {st.ipv4.length ? st.ipv4.join(', ') : st.status === 'running' ? (vm.type === 'container' ? 'no address yet' : 'no guest agent') : '–'}</span>
            {link && <span><span className="muted">Web interface</span> <a className="text-link" href={link} target="_blank" rel="noreferrer">{link}</a></span>}
            {links && <span><span className="muted">In Proxmox</span> <a className="text-link" href={links.page} target="_blank" rel="noreferrer">Open</a>, <a className="text-link" href={links.console} target="_blank" rel="noreferrer">Console</a></span>}
            <span><span className="muted">Net</span> ↓{fmtBytes(st.netin)} ↑{fmtBytes(st.netout)}</span>
          </div>
          {st.status === 'running' && (
            <div className="meters">
              <Meter label="CPU" value={Math.round(st.cpu * 100)} text={`${Math.round(st.cpu * 100)}% of ${st.cpus} vCPU`} />
              <Meter label="Memory" value={pct(st.mem, st.maxmem)} text={`${fmtBytes(st.mem)} / ${fmtBytes(st.maxmem)}`}
                hot={vm.type === 'container' ? undefined : false} title={vm.type === 'container' ? undefined : `Memory: ${fmtBytes(st.mem)} / ${fmtBytes(st.maxmem)}${CACHE}`} />
            </div>
          )}
        </>
      )}
    </div>
  )
}
