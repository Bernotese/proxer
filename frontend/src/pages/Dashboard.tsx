import { useEffect, useState, type ReactNode } from 'react'
import { api } from '../api'
import { Badge, Card, Led, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import RunButtons from '../components/RunButtons'
import { Meter, MiniUsage, fmtBytes, fmtUptime, liveState, useLiveStatus } from '../components/LiveStatus'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { go } from '../router'
import type { HostOut, Job, NodesInfo, ScheduleRow, StatusReport, UpdateReport, VMOut } from '../types'
import { connectionState, factsLine } from './hostUtils'
import { ago, describeCron, duration, runTitle, tone as runTone } from './jobUtils'
import {
  attention, failedRuns, machineStats, nextSchedules, nodeUsage, pendingUpdates, recentRuns, until,
  type AttentionItem, type DashboardData,
} from './dashboardUtils'

const POLL_MS = 30000
const MACHINES_SHOWN = 8
const RUNS_SHOWN = 7

const loadServices = () => api.serviceChecks()
type Polled<T> = { data: T | null; error: string | null }
/** Loads once and then every `ms`, while the tab is visible. An error keeps the data of the last good answer. */
function usePolled<T>(load: () => Promise<T>, ms = POLL_MS): Polled<T> {
  const [state, setState] = useState<Polled<T>>({ data: null, error: null })
  useEffect(() => {
    let stop = false
    let timer: number | undefined
    const tick = () => {
      if (document.hidden) { timer = window.setTimeout(tick, ms); return }
      load()
        .then((data) => { if (!stop) setState({ data, error: null }) })
        .catch((e) => { if (!stop) setState((s) => ({ data: s.data, error: (e as Error).message })) })
        .finally(() => { if (!stop) timer = window.setTimeout(tick, ms) })
    }
    tick()
    return () => { stop = true; window.clearTimeout(timer) }
  }, [load, ms])
  return state
}

/** The time in seconds, moved on every `ms`: "failed in the last 24 hours" and "in 5 min" follow the clock. */
function useNow(ms = POLL_MS) {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => { const t = window.setInterval(() => setNow(Date.now() / 1000), ms); return () => window.clearInterval(t) }, [ms])
  return now
}

const readBackups = () => api.backups()
const pct = (part: number, whole: number) => (whole ? Math.min(100, Math.round((part / whole) * 100)) : 0)

/** The start page: what there is, what is going on and what needs a person. It only reads; every part links on. */
export default function Dashboard() {
  const live = useLiveStatus()
  const vms = usePolled(api.vms)
  const hosts = usePolled(api.hosts)
  const jobs = usePolled(api.jobs, 10000)
  const updates = usePolled(api.updates)
  const drift = usePolled(api.drift)
  const nodes = usePolled(api.nodes)
  const certs = usePolled(api.certificates)
  const services = usePolled(loadServices)
  const schedules = usePolled(api.schedules)
  const backups = usePolled(readBackups, 5 * 60_000)
  const { canWrite, limited } = useRole()

  const now = useNow()
  const reports = updates.data?.vms ?? {}
  const data: DashboardData = {
    live, vms: vms.data ?? [], hosts: hosts.data?.hosts ?? [], jobs: jobs.data ?? [], updates: reports, drift: drift.data,
    services: services.data?.machines ?? [],
    certificates: certs.data?.certificates ?? [], schedules: schedules.data ?? [], backups: backups.data,
    broken: { hosts: hosts.data?.broken ?? {}, certificates: certs.data?.broken ?? {} },
  }
  const stats = machineStats(data.vms, live, reports)
  const needs = attention(data, now)
  const failed = failedRuns(data.jobs, now)
  const going = data.jobs.filter((j) => j.status === 'running' || j.status === 'queued').length
  const firstRun = !limited && vms.data?.length === 0 && hosts.data?.hosts.length === 0
  const drifting = new Set((drift.data?.items ?? []).map((i) => i.vm)).size
  const updateCount = Object.values(reports).reduce((n, r) => n + pendingUpdates(r), 0)

  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row">
            <h1>Overview</h1>
            <span className="page-facts" role="status">
              {going > 0 && <a className="fact" href="#/runs/going"><Led tone="busy" /><strong>{going}</strong> {going === 1 ? 'run' : 'runs'} going</a>}
              {live?.ok && <span className="fact">live, updated {new Date(live.checked * 1000).toLocaleTimeString()}</span>}
            </span>
          </div>
          <p>What Proxer manages, what is going on and what needs you. Every part opens the page behind it.</p>
        </div>
        <RunButtons />
      </header>

      <section className="dash-tiles" aria-label="Key figures">
        <Tile href="#/machines" value={vms.data ? stats.total : null} label={stats.total === 1 ? 'machine' : 'machines'} icon="machines"
          note={stats.missing > 0 && live?.ok ? `${stats.missing} not created` : undefined} />
        <Tile href="#/machines" value={vms.data && live ? stats.running : null} label="running" tone="ok"
          note={stats.busy > 0 ? `${stats.busy} busy` : undefined} />
        <Tile href="#/machines" value={vms.data && live ? stats.stopped : null} label="stopped" tone="off"
          note={stats.offSpec + stats.unknown > 0 ? `${stats.offSpec + stats.unknown} not as specified` : undefined} />
        <Tile href="#/drift" value={drift.data ? drifting : null} label="with drift"
          tone={drifting > 0 ? 'drift' : drift.data?.checked ? 'ok' : 'off'}
          note={drift.data ? (drift.data.checked ? `checked ${ago(drift.data.checked)}` : 'not checked yet') : undefined} />
        <Tile href="#/updates" value={updates.data ? updateCount : null} label={updateCount === 1 ? 'update pending' : 'updates pending'}
          tone={updateCount > 0 ? 'warn' : 'ok'} note={stats.withUpdates > 0 ? `on ${stats.withUpdates} ${stats.withUpdates === 1 ? 'machine' : 'machines'}` : undefined} />
        <Tile href={failed.length === 1 ? `#/jobs/${failed[0].id}` : '#/runs/failed'} value={jobs.data ? failed.length : null}
          label={failed.length === 1 ? 'failed run' : 'failed runs'} tone={failed.length > 0 ? 'bad' : 'ok'} note="last 24 hours" />
      </section>

      {firstRun && (
        <section className="card stack-gap" aria-label="Getting started">
          <div className="empty">
            <h3>Nothing here yet</h3>
            <p className="muted">Build an OS image, then create the first machine. A server that already runs is added as hardware.</p>
            <div className="row gap wrap">
              {canWrite && <button onClick={() => go('/vms/new')}><Icon name="plus" />Create a machine</button>}
              <button onClick={() => go('/images')}>Go to images</button>
              <button onClick={() => go('/hosts')}>Go to hardware</button>
            </div>
          </div>
        </section>
      )}

      <div className="dash-cols">
        <div className="dash-col">
          <AttentionCard items={needs} loading={!live || !vms.data || !jobs.data} />
          <MachinesCard vms={vms} live={live} updates={reports} />
          <RunsCard jobs={jobs} />
        </div>
        <div className="dash-col">
          <NodesCard nodes={nodes} />
          <UpdatesCard updates={updates} kinds={Object.fromEntries(data.hosts.map((h) => [h.host.name, 'host' as const]))} />
          <HostsCard hosts={hosts} />
          {!limited && <SchedulesCard schedules={schedules} now={now} />}
        </div>
      </div>
    </>
  )
}

/** A key figure. `value` null: still loading. The lamp carries the state; the number stays in the text colour. */
function Tile({ href, value, label, tone, icon, note }: { href: string; value: number | null; label: string; tone?: Tone; icon?: string; note?: string }) {
  return (
    <a className="dash-tile" href={href}>
      <span className="dash-tile-value">{value ?? '–'}</span>
      <span className="dash-tile-label">{icon ? <Icon name={icon} size={15} /> : <Led tone={value === null ? 'none' : tone ?? 'neutral'} />}{label}</span>
      <span className="dash-tile-note">{note ?? ' '}</span>
    </a>
  )
}

/** The head link of a card: the page behind it. */
const More = ({ href, children }: { href: string; children: ReactNode }) => <a className="dash-more" href={href}>{children}<Icon name="right" size={14} /></a>

/** A card's own loading and error lines. */
function CardState({ loading, error, what }: { loading: boolean; error: string | null; what: string }) {
  if (error) return <p className="dash-note warn-text" role="status"><Icon name="alert" size={14} />Cannot load {what}: {error}</p>
  return loading ? <p className="dash-note muted" role="status">Loading {what}…</p> : null
}

function AttentionCard({ items, loading }: { items: AttentionItem[]; loading: boolean }) {
  const title = <span className="row gap center"><Led tone={items.some((i) => i.tone === 'bad') ? 'bad' : items.length ? 'warn' : loading ? 'none' : 'ok'} />Needs attention</span>
  return (
    <Card title={title} actions={items.length > 0 ? <span className="muted small">{items.length} {items.length === 1 ? 'item' : 'items'}</span> : undefined}>
      {items.length === 0
        ? <p className="dash-note muted">{loading ? 'Checking…' : 'Nothing needs attention. Machines, runs, hosts and updates are as they should be.'}</p>
        : (
          <ul className="dash-list">
            {items.map((it) => (
              <li key={it.key}>
                <a className="dash-row" href={it.href}>
                  <Led tone={it.tone} />
                  <span className="dash-row-main"><span className="dash-row-title">{it.text}</span>{it.detail && <span className="dash-row-sub">{it.detail}</span>}</span>
                  <Icon name="right" size={15} className="dash-row-go" />
                </a>
              </li>
            ))}
          </ul>
        )}
    </Card>
  )
}

function MachinesCard({ vms, live, updates }: { vms: Polled<VMOut[]>; live: StatusReport | null; updates: Record<string, UpdateReport> }) {
  const list = vms.data ?? []
  // what needs a look comes first, then the order of the spec
  const rank = (v: VMOut) => { const t = liveState(live?.vms[v.vm.name], v.vm, live).tone; return t === 'bad' ? 0 : t === 'warn' ? 1 : v.drift > 0 ? 2 : 3 }
  const shown = [...list].sort((a, b) => rank(a) - rank(b)).slice(0, MACHINES_SHOWN)
  return (
    <Card title="Machines" actions={<More href="#/machines">{list.length > shown.length ? `All ${list.length} machines` : 'Machines'}</More>}>
      <CardState loading={!vms.data} error={vms.error} what="the machines" />
      {live && !live.ok && live.configured && <p className="dash-note warn-text" role="status">Live status unavailable: {live.error}</p>}
      {vms.data && list.length === 0 && <p className="dash-note muted">No machines yet. <a href="#/machines">Create the first one</a> on the Machines page.</p>}
      {shown.length > 0 && (
        <ul className="dash-list">
          {shown.map(({ vm, address, drift }) => {
            const st = live?.vms[vm.name]
            const state = liveState(st, vm, live)
            const running = st?.status === 'running'
            const ip = st?.ipv4[0] ?? address
            const pending = pendingUpdates(updates[vm.name])
            return (
              <li key={vm.name}>
                <a className="dash-row dash-machine" href={machineHref(vm.name)}>
                  <Led tone={state.tone} label={state.text} />
                  <span className="dash-row-main">
                    <span className="dash-row-title">{vm.name}
                      {drift > 0 && <Badge tone="drift">{drift} drift</Badge>}
                      {pending > 0 && <Badge tone="warn">{pending} {pending === 1 ? 'update' : 'updates'}</Badge>}
                    </span>
                    <span className={`dash-row-sub dash-state-${state.tone}`}>
                      {state.text}{running && st?.uptime ? ` ${fmtUptime(st.uptime)}` : ''}{state.hint ? `, ${state.hint}` : ''}
                    </span>
                  </span>
                  <span className="dash-machine-net">{ip ? <span className="ip">{ip}</span> : <span className="sub-line">no address yet</span>}</span>
                  <span className="dash-machine-load">{running && <MiniUsage st={st} />}</span>
                </a>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

function RunsCard({ jobs }: { jobs: Polled<Job[]> }) {
  const runs = recentRuns(jobs.data ?? [], RUNS_SHOWN)
  return (
    <Card title="Runs" actions={<More href="#/runs">All runs</More>}>
      <CardState loading={!jobs.data} error={jobs.error} what="the runs" />
      {jobs.data && runs.length === 0 && <p className="dash-note muted">No runs yet. A run starts from the rollout page, a job or a schedule.</p>}
      {runs.length > 0 && (
        <ul className="dash-list">
          {runs.map((j) => {
            const going = j.status === 'running' || j.status === 'queued'
            return (
              <li key={j.id}>
                <a className="dash-row" href={`#/jobs/${j.id}`}>
                  <Led tone={runTone(j.status)} label={j.status} />
                  <span className="dash-row-main">
                    <span className="dash-row-title">{runTitle(j)}</span>
                    <span className="dash-row-sub">{j.source}{j.actor ? ` · ${j.actor}` : ''}</span>
                  </span>
                  <span className={`dash-run-status status-${j.status}`}>{j.status}</span>
                  <span className="dash-run-when">{going ? `for ${duration(j.started ?? j.created)}` : `${ago(j.finished ?? j.created)} · ${duration(j.started ?? j.created, j.finished)}`}</span>
                </a>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

function NodesCard({ nodes }: { nodes: Polled<NodesInfo> }) {
  const info = nodes.data
  const rows = nodeUsage(info?.nodes ?? [])
  return (
    <Card title="Proxmox nodes" actions={<More href="#/settings/proxmox">Connection</More>}>
      <CardState loading={!info} error={nodes.error} what="the nodes" />
      {info && !info.ok && <p className="dash-note muted">No data from Proxmox: {info.error ?? 'not connected'}. Check the connection in the <a href="#/settings/proxmox">settings</a>.</p>}
      {info?.ok && rows.length === 0 && <p className="dash-note muted">Proxmox reports no nodes.</p>}
      {rows.map((n) => (
        <div key={n.node} className="dash-node">
          <div className="dash-node-head">
            <Led tone={n.online ? 'ok' : 'bad'} label={n.online ? 'online' : 'offline'} />
            <strong>{n.node}</strong>
            <span className="muted small">{n.online ? `up ${fmtUptime(n.uptime)} · ${n.cpus} CPU` : 'offline'}</span>
          </div>
          {n.online && (
            <div className="dash-node-meters">
              <Meter label="CPU" value={Math.round(n.cpu * 100)} text={`${Math.round(n.cpu * 100)}%`} title={`CPU: ${Math.round(n.cpu * 100)}% of ${n.cpus} cores`} />
              <Meter label="RAM" value={pct(n.mem, n.maxmem)} text={`${pct(n.mem, n.maxmem)}%`} title={`RAM: ${fmtBytes(n.mem)} / ${fmtBytes(n.maxmem)}`} />
              <Meter label="Disk" value={pct(n.disk, n.maxdisk)} text={`${pct(n.disk, n.maxdisk)}%`} title={`Root disk: ${fmtBytes(n.disk)} / ${fmtBytes(n.maxdisk)}`} />
            </div>
          )}
        </div>
      ))}
    </Card>
  )
}

function UpdatesCard({ updates, kinds }: { updates: Polled<{ vms: Record<string, UpdateReport> }>; kinds: Record<string, 'host'> }) {
  const reports = Object.values(updates.data?.vms ?? {})
  const open = reports.filter((r) => pendingUpdates(r) > 0 || (!r.error && r.summary?.reboot))
    .sort((a, b) => (b.summary?.security ?? 0) - (a.summary?.security ?? 0) || pendingUpdates(b) - pendingUpdates(a))
  return (
    <Card title="Updates" actions={<More href="#/updates">Updates</More>}>
      <CardState loading={!updates.data} error={updates.error} what="the updates" />
      {updates.data && reports.length === 0 && <p className="dash-note muted">Not checked yet. The update check runs on the Updates page or by a schedule.</p>}
      {reports.length > 0 && open.length === 0 && <p className="dash-note muted"><Led tone="ok" /> Every checked machine is up to date.</p>}
      {open.length > 0 && (
        <ul className="dash-list">
          {open.slice(0, 6).map((r) => {
            const s = r.summary!
            return (
              <li key={r.vm}>
                <a className="dash-row" href="#/updates" title={`Open the updates of ${r.vm}`}>
                  <Led tone={s.security ? 'bad' : 'warn'} />
                  <span className="dash-row-main">
                    <span className="dash-row-title">{r.vm}{kinds[r.vm] && <Badge>host</Badge>}</span>
                    <span className="dash-row-sub">
                      {[s.packages ? `${s.packages} ${s.packages === 1 ? 'package' : 'packages'}` : '', s.images_outdated ? `${s.images_outdated} container ${s.images_outdated === 1 ? 'image' : 'images'}` : '']
                        .filter(Boolean).join(' · ') || 'no updates'}
                    </span>
                  </span>
                  {s.security > 0 && <Badge tone="bad">{s.security} security</Badge>}
                  {s.reboot && <Badge tone="warn">reboot</Badge>}
                </a>
              </li>
            )
          })}
        </ul>
      )}
      {open.length > 6 && <p className="dash-note muted">and {open.length - 6} more</p>}
    </Card>
  )
}

function HostsCard({ hosts }: { hosts: Polled<{ hosts: HostOut[] }> }) {
  const list = hosts.data?.hosts ?? []
  return (
    <Card title="Physical hosts" actions={<More href="#/hosts">Hardware</More>}>
      <CardState loading={!hosts.data} error={hosts.error} what="the hosts" />
      {hosts.data && list.length === 0 && <p className="dash-note muted">None. A server that already runs is added under Machines and gets modules like a VM.</p>}
      {list.length > 0 && (
        <ul className="dash-list">
          {list.map(({ host, connection }) => {
            const c = connectionState(connection)
            return (
              <li key={host.name}>
                <a className="dash-row" href={machineHref(host.name, 'host')}>
                  <Led tone={host.enabled ? c.tone : 'off'} label={c.text} />
                  <span className="dash-row-main">
                    <span className="dash-row-title">{host.name}{!host.enabled && <Badge>off</Badge>}</span>
                    <span className="dash-row-sub">{connection.facts ? [connection.facts.os_name, factsLine(connection.facts)].filter(Boolean).join(' · ') : host.address}</span>
                  </span>
                  <span className={`dash-run-status dash-state-${c.tone}`}>{c.text}</span>
                </a>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

function SchedulesCard({ schedules, now }: { schedules: Polled<ScheduleRow[]>; now: number }) {
  const next = nextSchedules(schedules.data ?? [], 4)
  return (
    <Card title="Next schedules" actions={<More href="#/schedules">Schedules</More>}>
      <CardState loading={!schedules.data} error={schedules.error} what="the schedules" />
      {schedules.data && next.length === 0 && <p className="dash-note muted">Nothing is scheduled.</p>}
      {next.length > 0 && (
        <ul className="dash-list">
          {next.map((r) => (
            <li key={r.id}>
              <a className="dash-row" href="#/schedules">
                <Icon name="clock" size={15} className="dash-row-icon" />
                <span className="dash-row-main">
                  <span className="dash-row-title">{r.name || r.target || r.id}</span>
                  <span className="dash-row-sub">{r.job_def ? 'job' : r.action} · {describeCron(r.cron)}</span>
                </span>
                <span className="dash-run-when" title={new Date((r.next ?? 0) * 1000).toLocaleString()}>{until(r.next ?? 0, now)}</span>
              </a>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
