import { useEffect, useMemo, useState, type ReactNode } from 'react'
import FirstSteps from '../components/FirstSteps'
import { seen } from '../answers'
import { api } from '../api'
import { AppTable } from '../components/AppParts'
import { Icon } from '../components/icons'
import { AREA_HUE, IconTile, KIND_LOOK, runLook } from '../components/looks'
import { Meter, MiniUsage, fmtBytes, fmtUptime, useLiveStatus } from '../components/LiveStatus'
import { NodeMemory } from '../components/NodeMemory'
import RunButtons from '../components/RunButtons'
import { History } from '../components/ServiceChecks'
import { Badge, Card, Led, PageSkeleton } from '../components/ui'
import { useRole } from '../me'
import type { AppOut, AppSetOut, BackupOverview, Job, NodesInfo, RestoreTestBrief, ScheduleRow, ServiceMachine, StatusReport } from '../types'
import { ago, duration, runTitle, stateWord, tone as runTone } from './jobUtils'
import { isGoing } from './runList'
import StateLine from '../components/StateLine'
import { machineState, stateLook, useStates } from '../states'
import { backupText, hostItem, vmItem, type MachineItem } from './machineItems'
import {
  attention, headline, mergedHistory, nextSchedules, nodeUsage, pendingUpdates, startOfDay, todaysRuns, until,
  type AttentionItem, type DashboardData,
} from './dashboardUtils'

const POLL_MS = 30000
const NEEDS_SHOWN = 6
const MACHINES_SHOWN = 12
const RUNS_SHOWN = 8

const loadServices = () => api.serviceChecks(true)
type Polled<T> = { data: T | null; error: string | null }
/** Starts with the last answer of `url`, loads once and then every `ms`, while the tab is visible. An error keeps the data of the last good answer. */
function usePolled<T>(load: () => Promise<T>, url: string, ms = POLL_MS): Polled<T> {
  const [state, setState] = useState<Polled<T>>(() => ({ data: seen<T>(`/api/${url}`), error: null }))
  useEffect(() => {
    let stop = false
    let timer: number | undefined
    const tick = () => {
      if (document.hidden) { timer = window.setTimeout(tick, ms); return }
      load()
        .then((data) => { if (!stop) setState((s) => (s.data === data && !s.error ? s : { data, error: null })) })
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

/** True once every part has answered, or after a moment: one slow system must not keep the page empty. What comes later moves the page. */
const WAIT_MS = 1500
function useSettled(all: boolean) {
  const [late, setLate] = useState(false)
  const [done, setDone] = useState(all)
  if (all && !done) setDone(true)
  useEffect(() => { const t = window.setTimeout(() => setLate(true), WAIT_MS); return () => window.clearTimeout(t) }, [])
  return done || late
}

const readBackups = () => api.backups()
const readSpace = () => api.space()
const readNasUpdates = () => api.nasUpdates()
const NONE: never[] = []
const readSets = () => api.appSets()
const readNeeds = () => api.needs()
const readConnections = () => api.integrations()
const readDeletions = () => api.deletions()
const readTests = () => api.restoreTests()
const clock = (t: number) => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** The start page: what needs a person, how the machines are, where there is room, and the day. It only reads; every part links on. */
export default function Dashboard() {
  const live = useLiveStatus()
  const states = useStates()
  const vms = usePolled(api.vms, 'vms')
  const hosts = usePolled(api.hosts, 'hosts')
  const jobs = usePolled(api.jobs, 'jobs', 10000)
  const updates = usePolled(api.updates, 'updates')
  const drift = usePolled(api.drift, 'drift')
  const nodes = usePolled(api.nodes, 'nodes')
  const certs = usePolled(api.certificates, 'certificates')
  const services = usePolled(loadServices, 'service-checks?history=true')
  const schedules = usePolled(api.schedules, 'schedules')
  const backups = usePolled(readBackups, 'backups', 5 * 60_000)
  const space = usePolled(readSpace, 'space', 5 * 60_000)
  const nas = usePolled(readNasUpdates, 'nas-updates', 60 * 60_000)
  const connections = usePolled(readConnections, 'integrations')
  const apps = usePolled(api.apps, 'apps')
  const sets = usePolled(readSets, 'app-sets', 5 * 60_000)
  const tests = usePolled(readTests, 'restore-tests', 5 * 60_000)
  const deletions = usePolled(readDeletions, 'deletions')
  const needed = usePolled(readNeeds, 'needs', 5 * 60_000)
  const { limited } = useRole()
  const settled = useSettled([vms, hosts, jobs, apps, updates, drift, nodes, certs, services, schedules, backups].every((p) => p.data || p.error) && !!live)
  const now = useNow()

  const reports = useMemo(() => updates.data?.vms ?? {}, [updates.data])
  const data: DashboardData = {
    live, vms: vms.data ?? [], hosts: hosts.data?.hosts ?? [], jobs: jobs.data ?? [], updates: reports, drift: drift.data,
    services: services.data?.machines ?? [],
    certificates: certs.data?.certificates ?? [], schedules: schedules.data ?? [], backups: backups.data, apps: apps.data?.apps, nas: nas.data?.nas, space: space.data, deletions: deletions.data ?? [], connections: connections.data?.integrations ?? NONE, states,
    broken: { hosts: hosts.data?.broken ?? {}, certificates: certs.data?.broken ?? {}, integrations: connections.data?.broken ?? {}, apps: apps.data?.broken ?? {} },
  }
  const machines = useMemo(() => [
    ...(vms.data ?? []).map((v) => vmItem(v, live, reports[v.vm.name], machineState(states, v.vm.name))),
    ...(hosts.data?.hosts ?? []).map((h) => hostItem(h, reports[h.host.name], machineState(states, h.host.name))),
  ], [vms.data, hosts.data, live, reports, states])
  const needs = attention(data, now)
  // the heading makes a claim: only once everything it rests on has answered
  const loading = !live || !vms.data || !hosts.data || !jobs.data
  const parts: [string, Polled<unknown>][] = [['the machines', vms], ['the hardware', hosts], ['the runs', jobs], ['the apps', apps], ['the updates', updates], ['the drift', drift],
    ['the certificates', certs], ['the service checks', services], ['the schedules', schedules], ['the backups', backups], ['the updates of the NAS', nas], ['the disk space', space], ['the external services', connections], ['the deletions', deletions]]
  // a limited account is refused what is about every machine: that is no fault, only its own machines and runs count
  const failing = parts.filter(([, p], i) => p.error && (!limited || i < 4))
  const firstRun = !limited && vms.data?.length === 0 && hosts.data?.hosts.length === 0
  const virtual = machines.filter((m) => m.kind !== 'host')
  const blocked = needed.data?.features.filter((f) => f.state === 'missing').length ?? 0
  const going = data.jobs.filter((j) => isGoing(j) && !j.waiting).length
  const waiting = data.jobs.filter((j) => j.waiting).length

  if (!settled) return <PageSkeleton title="Overview" />
  return (
    <>
      <header className="page-head">
        <div>
          <h1>{loading ? 'Overview' : firstRun && !needs.length ? 'Nothing here yet' : failing.length && !needs.length ? 'Not everything could be read' : headline(needs)}</h1>
          <div className="page-facts over-facts" role="status">
            {live?.ok && virtual.length > 0 && <a className="fact" href="#/machines"><strong>{virtual.filter((m) => m.st?.status === 'running').length}</strong> of {virtual.length} machines run</a>}
            {going + waiting > 0 && <a className="fact" href={going ? '#/runs/going' : '#/runs/waiting'}><Led tone={going ? 'busy' : 'off'} />{going > 0 && <><strong>{going}</strong> {going === 1 ? 'run' : 'runs'} going</>}{waiting > 0 && `${going ? ', ' : ''}${waiting} waiting`}</a>}
            {drift.data && machines.length > 0 && <a className="fact" href="#/rollout/~drift">{drift.data.checked ? `drift checked ${ago(drift.data.checked)}` : 'drift not checked yet'}</a>}
            {blocked > 0 && <a className="fact" href="#/requirements"><Led tone="warn" /><strong>{blocked}</strong> {blocked === 1 ? 'function lacks' : 'functions lack'} something</a>}
            {live?.ok && <span className="fact">live, {clock(live.checked)}</span>}
          </div>
        </div>
        <RunButtons />
      </header>

      {failing.length > 0 && <div className="stack-gap">{failing.map(([what, p]) => <p key={what} className="dash-note warn-text" role="status"><Icon name="alert" size={14} />Cannot load {what}: {p.error}</p>)}</div>}
      {needs.length > 0 && <Needs items={needs} />}

      {firstRun && (
        <section className="card stack-gap" aria-label="Getting started">
          <div className="empty">
            <h2>Create the first machine</h2>
            <p className="muted">A server that already runs is added as hardware. <a href="#/requirements">Requirements</a> shows what is not set up yet.</p>
            <FirstSteps hardware steps />
          </div>
        </section>
      )}

      <div className="stack">
        {apps.data && apps.data.apps.length > 0 && <Apps apps={apps.data.apps} sets={sets.data?.sets ?? NONE} services={data.services} backups={backups.data} tests={tests.data?.tests ?? NONE} />}
        {machines.length > 0 && <Machines items={machines} live={live} services={data.services} backups={backups.data} />}
        <div className="over-two">
          <Room nodes={nodes} items={machines} whole={!limited} />
          <Today jobs={jobs.data} schedules={limited ? [] : data.schedules} now={now} />
        </div>
      </div>
    </>
  )
}

/** The head link of a card: the page behind it. */
const More = ({ href, children }: { href: string; children: ReactNode }) => <a className="dash-more" href={href}>{children}<Icon name="right" size={14} /></a>

/** What needs a person, worst first. A long list starts short; what is wrong is never behind the button. */
function Needs({ items }: { items: AttentionItem[] }) {
  const [all, setAll] = useState(false)
  const first = Math.max(NEEDS_SHOWN, items.filter((i) => i.tone === 'bad').length)
  const shown = all || items.length <= first + 1 ? items : items.slice(0, first)
  return (
    <section className="card stack-gap over-needs" aria-label="Needs attention">
      <ul className="dash-list">
        {shown.map((it) => (
          <li key={it.key}>
            <a className="dash-row" href={it.href}>
              <Led tone={it.tone} />
              <span className="dash-row-main"><span className="dash-row-title">{it.text}</span>{it.detail && <span className="dash-row-sub">{it.detail}</span>}</span>
              <span className="over-act"><span>{it.action}</span><Icon name="right" size={14} /></span>
            </a>
          </li>
        ))}
      </ul>
      {shown.length < items.length && <button className="link small over-all" onClick={() => setAll(true)}>Show {items.length - shown.length} more</button>}
    </section>
  )
}

function Apps({ apps, sets, services, backups, tests }: { apps: AppOut[]; sets: AppSetOut[]; services: ServiceMachine[]; backups: BackupOverview | null; tests: RestoreTestBrief[] }) {
  return (
    <Card title="Apps" mark={<IconTile look={['grid', AREA_HUE.apps]} size={14} />} actions={<More href="#/apps">All apps</More>}>
      <AppTable apps={apps} sets={sets} services={services} backups={backups} tests={tests} />
    </Card>
  )
}

/** How the services of a machine are, in a few words. */
function answers(s?: ServiceMachine): { text: string; tone: '' | 'bad' | 'warn' } {
  if (!s?.checks.length) return { text: '', tone: '' }
  const down = s.checks.filter((c) => c.status === 'failed'), good = s.checks.filter((c) => c.status === 'ok').length
  if (down.length) return { text: down.length === 1 ? `${down[0].name} does not answer` : `${down.length} of ${s.checks.length} do not answer`, tone: 'bad' }
  if (!good) return { text: 'could not be asked', tone: 'warn' }
  return { text: good === 1 ? `${s.checks.find((c) => c.status === 'ok')!.name} answers` : `${good} services answer`, tone: '' }
}

function Machines({ items, live, services, backups }: { items: MachineItem[]; live: StatusReport | null; services: ServiceMachine[]; backups: BackupOverview | null }) {
  const down = (m: MachineItem) => services.find((s) => s.name === m.name)?.checks.some((c) => c.status === 'failed')
  // what needs a look comes first, then the order of the workspace
  const own = (m: MachineItem) => m.own && stateLook(m.own).tone
  const rank = (m: MachineItem) => (m.tone === 'bad' || own(m) === 'bad' || down(m) ? 0 : m.tone === 'warn' || own(m) === 'warn' ? 1 : m.drift > 0 ? 2 : 3)
  const shown = [...items].sort((a, b) => rank(a) - rank(b)).slice(0, MACHINES_SHOWN)
  // a column that would stay empty is left out
  const checked = shown.some((m) => services.some((s) => s.name === m.name && s.checks.length))
  const saved = shown.some((m) => backupText(backups?.machines.find((b) => b.name === m.name), backups).text)
  const todo = shown.some((m) => m.drift > 0 || pendingUpdates(m.report) > 0)
  return (
    <Card title="Machines" mark={<IconTile look={['machines', AREA_HUE.machines]} size={14} />} actions={<More href="#/machines">{items.length > shown.length ? `All ${items.length} machines` : 'All machines'}</More>}>
      {live && !live.ok && live.configured && <p className="dash-note warn-text" role="status">Live status unavailable: {live.error}</p>}
      <table className="table fold over-machines">
        <thead><tr><th>Machine</th><th>Now</th>{checked && <th>Services, last 24 hours</th>}<th className="over-load">Load</th>{saved && <th>Backup</th>}{todo && <th>To do</th>}</tr></thead>
        <tbody>
          {shown.map((m) => {
            const checks = services.find((s) => s.name === m.name), says = answers(checks)
            const backup = backupText(backups?.machines.find((b) => b.name === m.name), backups)
            const pending = pendingUpdates(m.report)
            return (
              <tr key={m.name}>
                <td className="fold-mid"><div className="over-who"><IconTile look={KIND_LOOK[m.kind]} size={14} /><div><a className="over-name" href={m.href}>{m.name}</a><div className="sub-line">{m.address || (m.st?.found ? 'no address yet' : '')}</div></div></div></td>
                <td className="fold-mid">{m.own && <StateLine s={m.own} reason={false} />}{m.own?.state !== 'new' && !(m.kind === 'host' && m.own?.state === 'no_access') && <span className={`mrow-state ${m.own && m.tone === 'ok' ? '' : m.tone}`}><Led tone={m.tone} /><span>{m.text}{m.st?.status === 'running' && m.st.uptime ? ` ${fmtUptime(m.st.uptime)}` : ''}{m.hint ? `, ${m.hint}` : ''}</span></span>}</td>
                {checked && <td>{checks && says.text ? <><History rows={mergedHistory(checks)} /><div className={`small ${says.tone ? `${says.tone}-text` : 'muted'}`}>{says.text}</div></> : null}</td>}
                <td className="over-load">{m.st?.status === 'running' ? <MiniUsage st={m.st} vm={m.kind === 'vm'} /> : null}</td>
                {saved && <td className="small">{backup.text ? <a className={backup.tone ? `${backup.tone}-text` : 'muted'} href="#/backups"><span className="fold-word">backup </span>{backup.text.replace(/^backup /, '')}</a> : null}</td>}
                {todo && <td>{m.drift > 0 || pending > 0 ? <span className="chips">
                  {m.drift > 0 && <a className="badge drift" href={`#/rollout/~drift/${encodeURIComponent(m.name)}`}>{m.drift} drift</a>}
                  {pending > 0 && <a className="badge warn" href="#/updates">{pending} {pending === 1 ? 'update' : 'updates'}</a>}
                </span> : null}</td>}
              </tr>
            )
          })}
        </tbody>
      </table>
    </Card>
  )
}

/** Where another machine fits: the memory of each node, and the storages that hold disks. `whole`: the account sees every machine. */
function Room({ nodes, items, whole }: { nodes: Polled<NodesInfo>; items: MachineItem[]; whole: boolean }) {
  const info = nodes.data
  const rows = nodeUsage(info?.nodes ?? [])
  const disks = (info?.storages ?? []).filter((s) => s.maxdisk && /images|rootdir/.test(s.content ?? '')).sort((a, b) => a.storage.localeCompare(b.storage))
  const problem = nodes.error ?? (info && !info.ok ? info.error ?? 'not connected' : null)
  return (
    <Card title="Where there is room" mark={<IconTile look={['database', AREA_HUE.storage]} size={14} />} actions={<More href="#/storage">Storage</More>}>
      {problem ? <p className="dash-note muted">No data from Proxmox: {problem}. Check the connection in the <a href="#/settings/proxmox">settings</a>.</p>
        : !info ? <p className="dash-note muted" role="status">Reading Proxmox…</p>
          : rows.length === 0 ? <p className="dash-note muted">Proxmox reports no nodes.</p> : null}
      {rows.map((n) => {
        const full = n.maxdisk ? Math.round((n.disk / n.maxdisk) * 100) : 0
        return (
          <div key={n.node} className="dash-node">
            <div className="dash-node-head">
              <Led tone={n.online ? 'ok' : 'bad'} label={n.online ? 'online' : 'offline'} />
              <strong>{n.node}</strong>
              <span className="muted small">{n.online ? `up ${fmtUptime(n.uptime)}, ${n.cpus} CPU at ${Math.round(n.cpu * 100)}%` : 'offline'}
                {n.online && full > 0 && <span className={full >= 85 ? 'warn-text' : undefined}>, system disk {full}% full</span>}</span>
            </div>
            {/* somebody who sees only some machines would read a wrong sum */}
            {whole ? <NodeMemory node={n} items={items} /> : n.online && <p className="mem-text">{fmtBytes(Math.max(0, n.maxmem - n.mem))} memory free right now</p>}
          </div>
        )
      })}
      {disks.length > 0 && <ul className="store-list over-disks">{disks.map((s) => (
        <li key={s.storage}>
          <Icon name="disc" size={15} />
          <span className="store-name"><strong>{s.storage}</strong></span>
          <Meter label={`${fmtBytes(s.maxdisk! - (s.disk ?? 0))} free`} value={Math.round(((s.disk ?? 0) / s.maxdisk!) * 100)} text={`of ${fmtBytes(s.maxdisk!)}`} title={`${s.storage}: ${fmtBytes(s.disk ?? 0)} of ${fmtBytes(s.maxdisk!)} used`} />
        </li>
      ))}</ul>}
    </Card>
  )
}

/** The day: what still comes, what runs, and what ran since midnight. */
function Today({ jobs, schedules, now }: { jobs: Job[] | null; schedules: ScheduleRow[]; now: number }) {
  const runs = todaysRuns(jobs ?? [], now)
  const tomorrow = startOfDay(now, 1)
  const due = nextSchedules(schedules, schedules.length)
  const coming = due.filter((r) => r.next! < tomorrow).slice(0, 4)
  const later = coming.length === 0 ? due[0] : undefined
  const last = runs.length === 0 ? [...(jobs ?? [])].sort((a, b) => b.created - a.created)[0] : undefined
  return (
    <Card title="Today" mark={<IconTile look={['activity', AREA_HUE.activity]} size={14} />} actions={<More href="#/runs">All runs</More>}>
      {!jobs && <p className="dash-note muted" role="status">Loading the runs…</p>}
      {(coming.length > 0 || later) && <>
        <h3 className="over-part">Still to come</h3>
        <ul className="dash-list">
          {coming.map((r) => (
            <li key={r.id}><a className="dash-row over-line" href="#/checks/schedules">
              <Icon name="clock" size={15} className="dash-row-icon" />
              <span className="dash-row-main">{r.name || r.target || r.id}</span>
              <span className="over-when" title={new Date(r.next! * 1000).toLocaleString()}>{clock(r.next!)}, {until(r.next!, now)}</span>
            </a></li>
          ))}
          {later && <li><a className="dash-row over-line" href="#/checks/schedules">
            <Icon name="clock" size={15} className="dash-row-icon" /><span className="dash-row-main muted">Nothing more today. Next: {later.name || later.target || later.id}</span>
            <span className="over-when" title={new Date(later.next! * 1000).toLocaleString()}>{until(later.next!, now)}</span>
          </a></li>}
        </ul>
      </>}
      {jobs && <h3 className="over-part">So far</h3>}
      {jobs && runs.length === 0 && <p className="dash-note muted">{last ? <>Nothing ran today. The last run: <a href={`#/jobs/${last.id}`}>{runTitle(last)}</a>, {stateWord(last)} {ago(last.finished ?? last.created)}.</> : 'No runs yet. A run starts from the rollout page, a job or a schedule.'}</p>}
      {runs.length > 0 && <ul className="dash-list">
        {runs.slice(0, RUNS_SHOWN).map(({ job: j, times }) => {
          const going = isGoing(j), word = stateWord(j)
          return (
            <li key={j.id}><a className="dash-row over-line" href={`#/jobs/${j.id}`}>
              <Led tone={runTone(word)} label={word} />
              <IconTile look={runLook(j.action)} size={12} /><span className="dash-row-main"><span>{runTitle(j)}{times > 1 && <> <Badge title={`${times} runs today that ended like this; the link opens the last one`}>{times} times</Badge></>}</span></span>
              <span className="over-when">{word !== 'succeeded' && <span className={`status-${j.waiting ? 'waiting' : j.status}`}>{word}</span>} {j.waiting ? '' : going ? `for ${duration(j.started ?? j.created)}` : clock(j.finished ?? j.created)}</span>
            </a></li>
          )
        })}
      </ul>}
      {runs.length > RUNS_SHOWN && <p className="dash-note muted"><a href="#/runs">{runs.length - RUNS_SHOWN} more</a></p>}
    </Card>
  )
}
