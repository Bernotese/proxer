import { useEffect, useState, type ReactNode } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { baseId, moduleLabel } from '../modules'
import { useOpenChanges } from '../openChanges'
import { ago, runTitle, stateWord, tone, until } from '../pages/jobUtils'
import { backupCell } from '../pages/machineItems'
import { stepLabel } from '../runWords'
import { RUNS_LOOK, whenRuns } from '../whatRuns'
import type { BackupOverview, Baseline, Job, LoginUser, RunsJob, RunsMachine, ScheduleRow, VMOut } from '../types'
import DocsLink from './DocsLink'
import { Icon } from './icons'
import { IconTile, runLook, type Look } from './looks'
import { AgentSecrets } from './OnePassword'
import { Entries, Folder, RecordName } from './RunsParts'
import ServiceChecks from './ServiceChecks'
import { Card, Led } from './ui'

type EffectiveModule = VMOut['modules_effective'][number]
const RUNS = 6
const SOFTWARE = ['configure', 'deploy']

/** Everything about one machine at a glance: what runs on it and in which order, what happens when, the last runs, who may log in.
 *  `modules`: in the order a rollout does them, as saved. `onModules`, `onUsers`: open the settings where that is changed. */
export default function MachineOverview({ name, kind, appliance, modules, users, user, baseline, onModules, onUsers }: {
  name: string; kind: 'vm' | 'container' | 'host'; appliance?: boolean; modules: EffectiveModule[]; users: LoginUser[]; user: string
  baseline: Baseline | null; onModules: () => void; onUsers: () => void
}) {
  const { row, failed } = useRuns(name)
  const shared = modules.some((m) => baseId(m.id) === 'proxer-users' && m.source === 'baseline') ? (baseline?.users ?? []).filter((u) => !users.some((x) => x.name === u.name)) : []
  return (
    <div className="over-two">
      <div className="stack">
        <Card title="What runs here">
          {row && row.apps.length > 0 && <>
            <h3 className="over-part">Apps</h3>
            <ul className="mo-list">{row.apps.map((a) => <li key={a.id}><IconTile look={RUNS_LOOK.apps} size={12} /><span className="mo-main"><a href={`#/apps/${a.id}`}>{a.name}</a>{a.part === 'database' && <span className="muted small"> its database</span>}</span></li>)}</ul>
          </>}
          {appliance ? <p className="muted small">An appliance: set up in its own interface, Proxer installs nothing on it.</p> : <>
            <h3 className="over-part">Modules, in the order a rollout does them</h3>
            {modules.length === 0 && <p className="muted small">None yet.</p>}
            <Modules name={name} modules={modules} row={row} onModules={onModules} />
            <p className="muted small mo-note">Change a module, then roll out. It has no job of its own. <DocsLink to="modules" /></p>
          </>}
        </Card>
      <ServiceChecks name={name} />
      {row && row.dns.length + row.proxy.length + row.nas.length > 0 && <Card title="Connected">
        <div className="wr-cells">
          <Entries look={RUNS_LOOK.dns} title="DNS records" entries={row.dns} render={(d) => <RecordName d={d} />} />
          <Entries look={RUNS_LOOK.proxy} title="Proxy hosts" entries={row.proxy} render={(p) => <>{p.domains.map((d) => <a key={d} className="mono text-link" href={`http://${d}`} target="_blank" rel="noreferrer">{d}</a>)}<span className="muted small"> to port {p.target.split(':').pop()}</span></>} />
          <Entries look={RUNS_LOOK.nas} title="NAS folders" entries={row.nas} render={(f) => <Folder f={f} />} />
        </div>
      </Card>}
      </div>
      <div className="stack">
        <WhatHappens name={name} kind={kind} row={row} failed={failed} appliance={appliance} />
        <LastRuns name={name} />
        {!appliance && <Card title="Users" actions={<button className="small" onClick={onUsers}><Icon name="edit" size={14} />Change</button>}>
          <ul className="mo-list">
            {users.map((u) => <User key={u.name} u={u} from="this machine" />)}
            {shared.map((u) => <User key={u.name} u={u} from="baseline" />)}
            <li><IconTile look={['key', 'gray']} size={12} /><span className="mo-main"><span className="mono">{user}</span><span className="sub-line">Proxer’s own login</span></span></li>
          </ul>
        </Card>}
        <AgentSecrets owner={name} what="the secrets of this machine" card />
      </div>
    </div>
  )
}

/** What the workspace says about one machine (GET /api/what-runs). */
export function useRuns(name: string): { row: RunsMachine | null; failed: boolean } {
  const [got, setGot] = useState<{ name: string; row: RunsMachine | null } | null>(null)
  useEffect(() => {
    if (!name) return
    let gone = false
    api.whatRuns(name).then((r) => { if (!gone) setGot({ name, row: r.machines[0] ?? null }) }).catch(() => { if (!gone) setGot({ name, row: null }) })
    return () => { gone = true }
  }, [name])
  const mine = got?.name === name ? got : null
  return { row: mine?.row ?? null, failed: !!mine && !mine.row }
}

function User({ u, from }: { u: LoginUser; from: string }) {
  const facts = [u.ssh_keys.length ? `${u.ssh_keys.length} SSH ${u.ssh_keys.length === 1 ? 'key' : 'keys'}` : 'no key: cannot log in', u.sudo && 'sudo', `from ${from === 'baseline' ? 'the baseline' : from}`]
  return <li><IconTile look={['users', 'blue']} size={12} /><span className="mo-main"><span className="mono">{u.name}</span><span className="sub-line">{facts.filter(Boolean).join(' · ')}</span></span></li>
}

/** One line per module, with where it comes from and the way to change it. */
function Modules({ name, modules, row, onModules }: { name: string; modules: EffectiveModule[]; row: RunsMachine | null; onModules: () => void }) {
  const open = useOpenChanges()?.machines.find((m) => m.name === name)
  const waiting = new Set((open?.changes ?? []).flatMap((c) => (c.area === 'guest' ? [c.module] : [])))
  const known = new Map((row?.modules ?? []).map((m) => [m.id, m]))
  const all = modules.map((m, i) => ({ m, i, late: waiting.has(m.id) || open?.kind === 'new' }))
  const calm = all.filter((x) => x.m.source === 'baseline' && !x.late), folds = calm.length > 3 && calm.length < all.length
  const list = (shown: typeof all) => (
    <ol className="mo-list mo-order">
      {shown.map(({ m, i, late }) => {
        const label = moduleLabel(m.id, known.get(m.id)?.name ?? baseId(m.id)), app = m.source.startsWith('app:') ? m.source.slice(4) : ''
        const appName = row?.apps.find((a) => a.id === app)?.name ?? app
        return (
          <li key={m.id}>
            <span className="mo-no">{i + 1}</span>
            <span className="mo-main">
              <span>{baseId(m.id) === 'proxer-users' ? label : <a href={`#/modules/${baseId(m.id)}`}>{label}</a>}{late && <span className="warn-text small"> not rolled out</span>}</span>
              <span className="sub-line">{m.source === 'baseline' ? 'from the baseline' : app ? `from the app ${appName}` : 'of this machine'}</span>
            </span>
            {m.source === 'baseline' ? <a className="mo-change" aria-label={`Change ${label} in the baseline`} href="#/modules/~baseline">Change</a>
              : app ? <a className="mo-change" aria-label={`Change ${label} in the app`} href={`#/apps/${app}`}>Change</a>
                : <button type="button" className="mo-change" aria-label={`Change ${label}`} onClick={onModules}>Change</button>}
          </li>
        )
      })}
    </ol>
  )
  if (!folds) return list(all)
  // the same on almost every machine: behind its number, each with its place in the order
  return <>{list(all.filter((x) => !calm.includes(x)))}<details className="ro-fold"><summary>{calm.length} from the baseline</summary>{list(calm)}</details></>
}

function Row({ look, title, children, side }: { look: Look; title: ReactNode; children: ReactNode; side?: ReactNode }) {
  return <li><IconTile look={look} size={12} /><span className="mo-main"><span>{title}</span><span className="sub-line wrap">{children}</span></span>{side && <span className="over-when">{side}</span>}</li>
}

/** What starts without anybody clicking, for one machine: its jobs, its backup, and the checks of Proxer that look at it. */
export function WhatHappens({ name, kind, row, failed, appliance }: { name: string; kind: 'vm' | 'container' | 'host'; row: RunsMachine | null; failed?: boolean; appliance?: boolean }) {
  const [schedules, setSchedules] = useState(() => seen<ScheduleRow[]>('/api/schedules') ?? [])
  const [backups, setBackups] = useState(() => seen<BackupOverview>('/api/backups'))
  useEffect(() => {
    api.schedules().then(setSchedules).catch(() => {})
    api.backups().then(setBackups).catch(() => {})
  }, [])
  const jobs = row?.jobs ?? []
  const next = (j: RunsJob) => { const at = schedules.filter((s) => s.job_def === j.id && s.enabled && s.next).map((s) => s.next!); return j.enabled && at.length ? until(Math.min(...at)) : undefined }
  const checks = schedules.filter((s) => s.enabled && !s.job_def && (s.action === 'drift' || s.action === 'updates'))
  const saved = backups?.machines.find((b) => b.name === name), last = backupCell(saved, backups, kind)
  const rollsOut = jobs.some((j) => j.enabled && j.schedules.length > 0 && j.actions.some((a) => SOFTWARE.includes(a)))
  return (
    <Card title="What happens when" actions={<a className="dash-more" href="#/checks/schedules">Schedules<Icon name="right" size={14} /></a>}>
      {!row && !failed ? <p className="muted small" role="status">Reading…</p> : (
        <ul className="mo-list">
          {!rollsOut && !appliance && <Row look={['play', 'teal']} title="Rollout">Only when you start one. No schedule changes this machine.</Row>}
          {jobs.map((j) => <Row key={j.id} look={RUNS_LOOK.jobs} title={<a href={`#/jobs/def/${j.id}`}>{j.name}</a>} side={next(j)}>{j.actions.map((a, i) => (i ? stepLabel(a).toLowerCase() : stepLabel(a))).join(', ')} · {whenRuns(j)}</Row>)}
          {kind !== 'host' && <Row look={RUNS_LOOK.backup} title={<a href="#/backups">Backup</a>}>
            <span className={last.tone ? `${last.tone}-text` : undefined}>{last.none ? `${last.text}${last.why ? `: ${last.why.charAt(0).toLowerCase()}${last.why.slice(1)}` : ''}` : last.text}</span>{saved?.state !== 'none' && !jobs.some((j) => j.actions.includes('vm-backup')) && ' · no job makes one'}</Row>}
          {checks.map((s) => <Row key={s.id} look={runLook(s.action)} title={<a href="#/checks">{s.name}</a>} side={until(s.next)}>changes nothing</Row>)}
        </ul>
      )}
    </Card>
  )
}

/** The runs that worked on a machine; `also`: others that belong here. */
export function LastRuns({ name, title = 'Last runs', also }: { name: string; title?: string; also?: (j: Job) => boolean }) {
  const [jobs, setJobs] = useState(() => seen<Job[]>('/api/jobs'))
  useEffect(() => {
    const load = () => { if (!document.hidden) api.jobs().then(setJobs).catch(() => {}) }
    load()
    const t = window.setInterval(load, 10000)
    return () => window.clearInterval(t)
  }, [])
  const runs = (jobs ?? []).filter((j) => also?.(j) || j.target === name || j.machines?.includes(name)).slice(0, RUNS)
  return (
    <Card title={title} actions={<a className="dash-more" href="#/runs">All runs<Icon name="right" size={14} /></a>}>
      {runs.length === 0 ? <p className="muted small" role="status">{jobs ? 'Nothing ran yet.' : 'Reading…'}</p> : <ul className="dash-list">{runs.map((j) => (
        <li key={j.id}><a className="dash-row over-line" href={`#/jobs/${j.id}`}><Led tone={tone(stateWord(j))} label={stateWord(j)} /><IconTile look={runLook(j.action)} size={12} />
          <span className="dash-row-main">{runTitle(j)}</span><span className="over-when">{ago(j.finished ?? j.created)}</span></a></li>
      ))}</ul>}
    </Card>
  )
}
