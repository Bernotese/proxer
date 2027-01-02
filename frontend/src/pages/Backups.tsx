import { Fragment, useCallback, useEffect, useState, type ReactNode } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { plural } from '../hub'
import DocsLink from '../components/DocsLink'
import GoodToKnow from '../components/GoodToKnow'
import { copyText } from '../copy'
import { DISK_FULL, Meter, fmtBytes, fmtUptime } from '../components/LiveStatus'
import { StateFacts, StateRows } from '../components/StateList'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { Badge, Card, Empty, ErrorBox, Field, Led, ReadOnlyNote, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { go } from '../router'
import { listStates, useStateList } from '../stateList'
import type { BackupGuide, BackupMachine, BackupOverview, BackupServer, BackupSetup, BackupSetupIn, BackupState, BackupStep, JobAction, NodesInfo, ProxmoxJobs, PbsKeep, PbsRun, RestoreTestBrief, RestoreTestList } from '../types'
import { KEEP, KEEP_DEFAULT, ago, describeCron, keepText, when } from './jobUtils'
import OwnBackupCard from './OwnBackup'
import { RestoreDialog } from './RestoreDialog'
import { LastTest, RestoreTestsCard, TestDialog } from './RestoreTests'

/** What a machine's backups are worth, in the lamps and words of the UI. */
const STATE: Record<BackupState, { tone: Tone | 'none'; word: string; help: string }> = {
  ok: { tone: 'ok', word: 'backed up', help: 'The newest backup is recent enough.' },
  overdue: { tone: 'warn', word: 'overdue', help: 'The newest backup is older than the connection allows.' },
  failed: { tone: 'bad', word: 'damaged', help: 'The newest backup did not pass the verification of the backup server.' },
  missing: { tone: 'warn', word: 'no backup', help: 'No backup on any storage Proxer can see.' },
  unknown: { tone: 'none', word: 'unknown', help: 'A backup storage could not be read, or there is none.' },
  none: { tone: 'off', word: 'not needed', help: 'Nothing to back up.' },
}
const STEP: Record<BackupStep['state'], { tone: Tone | 'none'; word: string }> = {
  done: { tone: 'ok', word: 'done' }, todo: { tone: 'warn', word: 'to do' }, waiting: { tone: 'none', word: 'waiting' }, error: { tone: 'bad', word: 'problem' },
}
const RUN_LABEL: Partial<Record<JobAction, string>> = { 'nas-apply': 'Create on the NAS', deploy: 'Create the machine', 'pbs-apply': 'Set it up', 'vm-backup': 'Back up all machines now' }
const POLL_MS = 15000
/** What needs somebody comes first. */
const ORDER: BackupState[] = ['failed', 'missing', 'overdue', 'unknown', 'ok', 'none']

export default function Backups() {
  const { canWrite, limited, can, role } = useRole()
  const [data, setData] = useState(() => seen<BackupOverview>('/api/backups'))
  const [setup, setSetup] = useState<BackupSetup | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [open, setOpen] = useState<string | null>(null)
  const [form, setForm] = useState(false)
  const [asked, setAsked] = useState(0)
  const [tests, setTests] = useState(() => seen<RestoreTestList>('/api/restore-tests'))
  const [restoring, setRestoring] = useState<{ machine: BackupMachine; backup?: string } | null>(null)
  const [chosen, setChosen] = useState('')
  const [testing, setTesting] = useState<string | true | null>(null)

  const load = useCallback((fresh = false) => {
    const parts: Promise<unknown>[] = [api.backups(fresh).then(setData), api.restoreTests().then(setTests)]
    // the setup says what the whole installation needs: nothing for somebody who is limited to some machines
    if (!limited) parts.push(api.backupSetup().then(setSetup))
    return Promise.all(parts).then(() => setError(null)).catch((e) => setError((e as Error).message)).finally(() => setLoading(false))
  }, [limited])
  const unfinished = !!setup?.setups.some((s) => !s.done)
  useEffect(() => { void load() }, [load])
  // while a setup is open its steps change by themselves: a run ends, the command is run on the host
  useEffect(() => {
    if (!unfinished) return
    const t = window.setInterval(() => { if (!document.hidden) void load(true) }, POLL_MS)
    return () => window.clearInterval(t)
  }, [unfinished, load])

  const run = async (action: JobAction, target?: string | null, options?: Record<string, unknown>) => {
    setError(null)
    try { const job = await (options ? api.startJob(action, target, options) : api.startJob(action, target)); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const runJob = async (id: string) => {
    setError(null)
    try { const job = await api.runJobDef(id); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const connected = !!data?.connections.length
  // without a backup server a backup has to say where it goes
  const plain = connected || limited || !data ? [] : usableStorages(data)
  const nodes = new Set((data?.machines ?? []).flatMap((m) => (m.vmid && m.node ? [m.node] : [])))
  const forAll = (s: PlainStorage) => [...nodes].every((n) => s.nodes.includes(n))
  const place = plain.find((s) => s.name === chosen) ?? plain.find(forAll) ?? plain[0]
  // Proxmox writes a backup on the node the machine runs on, and not every node has every storage
  const placeFor = (m: BackupMachine) => [place, ...plain].find((s) => s && (!m.node || s.nodes.includes(m.node)))?.name
  const backUp = (m: BackupMachine) => run('vm-backup', m.name, connected || limited ? undefined : { storage: placeFor(m) })
  const backUpAll = () => run('vm-backup', null, connected || !place ? undefined : { storage: place.name })
  // every job that backs up a machine, once
  const backupJobs = [...new Map((data?.machines ?? []).flatMap((m) => m.jobs).map((j) => [j.id, j])).values()]
  const nightly = async (storage: string) => {
    setError(null)
    try {
      await api.saveJobDef({
        id: 'nightly-backup', name: 'Nightly backup', description: `Backs up every machine to ${storage}.`, enabled: true,
        stages: [{ name: 'Backup', steps: [{ name: 'All machines', action: 'vm-backup', hosts: { all: true, names: [], tags: [], exclude: [] }, modules: null, target: null, options: { storage }, continue_on_error: false }] }],
        triggers: { schedules: ['0 1 * * *'], api: false }, notify: { channels: [] }, params: {},
      }, true)
      await load(true)
    } catch (e) { setError((e as Error).message) }
  }
  const machines = [...(data?.machines ?? [])].sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || a.name.localeCompare(b.name))
  const plans = plansOf(machines)
  const count = (s: BackupState) => machines.filter((m) => m.state === s).length
  const testable = tests && !tests.network ? machines.filter((m) => m.count > 0 && !m.server && can(m.name)).map((m) => m.name) : []
  // a test that was not carried out says nothing about the backup: the one before it still counts
  const lastTest = (name: string) => {
    const own = tests?.tests.filter((t) => t.machine === name) ?? []
    return own.find((t) => t.result !== 'error') ?? own[0]
  }
  // a good backup that no job repeats, or whose test failed, is not the end of it
  const list = useStateList(machines, (m) => m.state, (m) => m.state === 'none' || (m.state === 'ok' && m.jobs.length > 0 && lastTest(m.name)?.result !== 'failed'))
  const nothing = !!setup && setup.setups.length === 0

  // while no machine has a backup the way to one comes first, after that the machines do
  // decided once per visit: a refresh must not move the card, or what was typed in it is lost
  const [backedUp, setBackedUp] = useState<boolean | null>(null)
  if (backedUp === null && data && !data.error) setBackedUp(count('ok') > 0)
  const covered = !!backedUp && !form
  const start = (
    <>
        {nothing && setup && (form
          ? <SetupForm nas={setup.nas} place={setup.place} onCancel={() => setForm(false)} onDone={(job, start) => { if (start) void runJob(job); else go(`/jobs/def/${encodeURIComponent(job)}`) }} />
          : (
            <Card>
              <Empty title="No backup server yet" action={canWrite ? <button className="primary" onClick={() => setForm(true)}>Set up a backup server…</button> : <ReadOnlyNote role={role} />}>
                Proxer can set one up on a small VM, with the backups on your NAS. Updates of apps need one. Runs already? <a href="#/integrations/new/pbs">Connect it</a> instead. <DocsLink to="backupServer" />
              </Empty>
            </Card>
          ))}
        {data && !data.error && setup && !connected && !form && (
          <PlainStorages storages={plain} place={place} all={!!place && forAll(place)} commands={setup.storage_commands ?? {}} onPlace={setChosen} onRun={canWrite && machines.some((m) => m.vmid) ? backUpAll : undefined}
            jobs={backupJobs} unscheduled={machines.filter((m) => m.vmid && !m.jobs.length).length}
            onNightly={canWrite && !limited && place && !backupJobs.some((j) => j.id === 'nightly-backup') ? () => nightly(place.name) : undefined} />
        )}
    </>
  )

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Backups</h1>
          <p>Whole machines, backed up by Proxmox. <DocsLink to="backups" /></p>
        </div>
        <div className="row gap">
          <button disabled={loading} onClick={() => { setLoading(true); setAsked((n) => n + 1); void load(true) }}>{loading ? 'Reading…' : 'Refresh'}</button>
          {canWrite && connected && !unfinished && <button className="primary" title="Back up every machine now" onClick={backUpAll}><Icon name="play" />Back up all now</button>}
        </div>
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['machine_backups', 'restore_tests', 'own_backup']} />
      {data?.error && <p className="status-line warn-text"><Led tone="warn" />Proxmox unavailable, the backups are unknown: {data.error}</p>}
      <div className="stack">
        {!covered && start}
        {setup?.setups.filter((s) => !s.done).map((s) => <Guide key={s.id} guide={s} canWrite={canWrite} onRun={run} onJob={runJob} />)}
        {data && machines.length > 0 && (
          <Card title="Machines">
            <StateFacts of="machines" filter={list.filter} onFilter={list.setFilter} states={listStates(ORDER, STATE, list.count)} />
            <div>
              <table className="table fold">
                <thead><tr><th>Machine</th><th>State</th><th>Newest backup</th><th>Backups</th><th>Schedule</th><th>Restore test</th><th><span className="sr-only">Actions</span></th></tr></thead>
                <tbody>
                  <StateRows list={list} cols={7} fine="more, nothing to do" row={(m) => (
                    <MachineRow key={m.name} m={m} open={open === m.name} onToggle={() => setOpen(open === m.name ? null : m.name)}
                      test={lastTest(m.name)} onTest={testable.includes(m.name) ? () => setTesting(m.name) : undefined}
                      onRestore={can(m.name) && can(m.name, 'delete') && !m.server && m.backups.some((b) => b.verified !== 'failed') ? (backup) => setRestoring({ machine: m, backup }) : undefined}
                      onRun={can(m.name) && !m.server && m.vmid && (connected || limited || placeFor(m)) ? () => backUp(m) : undefined} />
                  )} />
                </tbody>
              </table>
            </div>
          </Card>
        )}
        {plans.length > 0 && (
          <Card title="Schedules">
            <ul className="nas-alerts">
              {plans.map((p) => (
                <li key={p.id}><Icon name="clock" />
                  <span><a href={`#/jobs/def/${encodeURIComponent(p.id)}`}><strong>{p.name}</strong></a> <span className="muted">{p.schedules.map(describeCron).join(', ')},
                    {' '}{p.machines.length === 1 ? p.machines[0] : `${p.machines.length} machines`}{startedBy(data?.proxmox_jobs, p.id)}</span></span></li>
              ))}
            </ul>
            {data?.proxmox_jobs && <InProxmox jobs={data.proxmox_jobs} onChanged={() => load(true)} />}
          </Card>
        )}
        {covered && start}
        {tests && (tests.tests.length > 0 || machines.some((m) => m.count > 0)) && (
          <RestoreTestsCard data={tests} limited={limited} onTest={testable.length ? () => setTesting(true) : undefined} />
        )}
        {restoring && <RestoreDialog {...restoring} onClose={() => setRestoring(null)} />}
        {testing && <TestDialog machines={testable} machine={testing === true ? undefined : testing} onClose={() => setTesting(null)} />}
        {data && !limited && data.connections.map((c) => <Server key={c.id} {...c} onRun={canWrite ? (action) => run(action, c.id) : undefined} />)}
        {!limited && <OwnBackupCard refresh={asked} />}
        {data && data.storages.some((s) => !data.connections.some((c) => c.storage === s.storage)) && (
          <Card title="Other backup storages in Proxmox">
            <ul className="nas-alerts">
              {data.storages.filter((s) => !data.connections.some((c) => c.storage === s.storage)).map((s) => (
                <li key={`${s.node}/${s.storage}`}><Led tone={!s.enabled ? 'off' : s.error || !s.active ? 'bad' : 'ok'} label={!s.enabled ? 'disabled' : s.error || !s.active ? 'not reachable' : 'reachable'} />
                  <span><strong>{s.storage}</strong> <span className="muted small">{s.type} on {s.node}{s.total && s.used != null ? `, ${fmtBytes(s.used)} of ${fmtBytes(s.total)} used` : ''}{s.error ? `: ${s.error}` : ''}</span></span></li>
              ))}
            </ul>
          </Card>
        )}
      </div>
    </>
  )
}

type PlainStorage = { name: string; nodes: string[] }
/** The storages of Proxmox a backup can go to right now, each with the nodes that can use it. */
function usableStorages(data: BackupOverview): PlainStorage[] {
  const out = new Map<string, string[]>()
  for (const s of data.storages) if (s.enabled && s.active && !s.error) out.set(s.storage, [...(out.get(s.storage) ?? []), ...(s.nodes ?? [s.node])])
  return [...out].map(([name, nodes]) => ({ name, nodes }))
}

/** Who starts the backups of a job, as the end of its line. */
const startedBy = (j: ProxmoxJobs | null | undefined, id: string) => {
  if (!j || !['ok', 'error'].includes(j.state)) return ''
  const own = j.own.find((o) => o.job === id)
  return own ? `, started by Proxer: ${own.why}` : j.jobs.some((x) => x.job === id) ? ', started by Proxmox' : ''
}

/** Whether Proxmox has a backup job for the schedules, and what is missing for it. */
function InProxmox({ jobs, onChanged }: { jobs: ProxmoxJobs; onChanged: () => Promise<unknown> }) {
  const { admin } = useRole()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const sync = async (enabled?: boolean) => {
    setBusy(true); setError(null)
    try { await api.syncBackupJobs(enabled); await onChanged() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  if (jobs.state === 'none' && jobs.enabled) return null
  return (
    <div className="stack tight">
      <ErrorBox error={error} />
      {jobs.state === 'ok' && jobs.jobs.length > 0 && <p><Led tone="ok" /> In Proxmox under Datacenter &gt; Backup as {jobs.jobs.map((j, i) => <span key={j.id}>{i > 0 && ', '}<code>{j.id}</code></span>)}. Change it here, not there. <DocsLink to="backupJobs" /></p>}
      {jobs.state === 'error' && <p className="status-line warn-text"><Led tone="warn" />The backup jobs in Proxmox could not be compared: {jobs.error}</p>}
      {jobs.state === 'off' && <p className="muted">Proxer starts the backups itself, there is no backup job in Proxmox. <DocsLink to="backupJobs" /></p>}
      {jobs.state === 'rights' && <>
        <p><Led tone="none" /> Proxer starts these backups itself. With one more right it keeps a real backup job in Proxmox, which then runs without Proxer too. <DocsLink to="backupJobs" /></p>
        {jobs.command && admin && <details><summary>Set up the backup job in Proxmox</summary>
          <div className="stack tight">
            <p className="muted small">Run this once as root on the Proxmox host. Proxer may then change settings of the whole datacenter, such as backup jobs and the firewall there, and the storage of the backups. Nodes and other machines are not part of it.</p>
            <pre className="code">{jobs.command}</pre>
            <div className="row gap center"><button type="button" onClick={() => { void copyText(jobs.command!).then(() => setCopied(true)) }}>{copied ? 'Copied' : 'Copy'}</button>
              <button type="button" className="primary" disabled={busy} onClick={() => sync()}>{busy ? 'Checking…' : 'I ran it, check'}</button></div>
          </div>
        </details>}
      </>}
      {admin && jobs.state !== 'rights' && <div className="row gap center">
        {jobs.enabled && <button type="button" className="small" disabled={busy} onClick={() => sync()}>{busy ? 'Comparing…' : 'Compare now'}</button>}
        <button type="button" className="small" disabled={busy} title={jobs.enabled ? 'Removes the backup job from Proxmox. Proxer starts the backups itself.' : 'Proxer creates the backup job in Proxmox.'} onClick={() => sync(!jobs.enabled)}>{jobs.enabled ? 'Without a job in Proxmox' : 'Use a job in Proxmox'}</button>
      </div>}
    </div>
  )
}

/** The way without a backup server: Proxmox writes whole archives to one of its storages. */
function PlainStorages({ storages, place, all, commands, jobs, unscheduled, onPlace, onRun, onNightly }: {
  storages: PlainStorage[]; place?: PlainStorage; all: boolean; commands: Record<string, string>; onPlace: (s: string) => void; onRun?: () => void
  /** the jobs that back machines up already; `onNightly` creates one for every night, undefined for who may not */
  jobs: { id: string; name: string }[]; onNightly?: () => void
  /** how many machines no job backs up: the offer stays while there are some */
  unscheduled: number
}) {
  const command = place && commands[place.name]
  return (
    <Card title="Without a backup server" actions={onRun && place && all && <button title={`Back up every machine to ${place.name} now`} onClick={onRun}><Icon name="play" />Back up all now</button>}>
      <div className="stack">
        <p>Archives on a storage of Proxmox need more space, and nothing verifies them. <DocsLink to="backupWithoutServer" /></p>
        {place ? <>
          {storages.length > 1
            ? <Field label="Storage" hint="Where “Back up all now” and “Back up now” on this page write to"><select value={place.name} onChange={(e) => onPlace(e.target.value)}>{storages.map((s) => <option key={s.name}>{s.name}</option>)}</select></Field>
            : <p>Backups started on this page go to <strong>{place.name}</strong>.</p>}
          {!all && <p className="warn small"><Icon name="alert" size={13} /><span>Only {place.nodes.join(', ')} can use {place.name}. Machines on other nodes cannot be backed up there, so there is no backup of all at once.</span></p>}
          {jobs.length > 0 && <p><Led tone={unscheduled ? 'warn' : 'ok'} /> On a schedule: {jobs.map((j, i) => <span key={j.id}>{i > 0 && ', '}<a href={`#/jobs/def/${encodeURIComponent(j.id)}`}>{j.name}</a></span>)}{unscheduled > 0 && `, but not for ${plural(unscheduled, 'machine')} (the column Schedule below says which)`}.</p>}
          {(jobs.length === 0 || unscheduled > 0) && all && onNightly && (
              <div className="row gap center wrap">
                <button onClick={onNightly}><Icon name="clock" />Back up every night to {place.name}</button>
                <span className="muted small">Creates the job “Nightly backup” for all machines, at 01:00.</span>
              </div>
            )}
          {command && <details><summary>Proxmox refuses the backup?</summary><GrantCommand storage={place.name} command={command} /></details>}
          <details><summary>Another storage?</summary><StorageSteps /></details>
          <details><summary>Another schedule, and old backups</summary><ul className="plain-list">
            <li><strong>Another time or only some machines:</strong> <a href="#/jobs/new">create a job</a> with the step “Machine backup”, <strong>{place.name}</strong> as its storage in Proxmox, and a time.</li>
            <li><strong>Old backups:</strong> Proxer deletes none, and a full storage stops the next backup. Thin them out on the Proxmox host, for example with <code>pvesm prune-backups {place.name} --keep-last 7</code>. It covers every backup on this storage, also those of machines Proxer does not manage.</li>
          </ul></details>
        </> : <NoStorage />}
      </div>
    </Card>
  )
}

function GrantCommand({ storage, command }: { storage: string; command: string }) {
  return (
    <div className="stack tight">
      <p className="muted small">Run this once as root on the Proxmox host. It lets Proxer make backups and write to {storage}.
        {command.includes(' /vms ') ? <> <strong>It covers every machine on Proxmox</strong>, because no pool is set under Settings.</> : ' It covers the machines in Proxer’s pool and this one storage.'}</p>
      <pre className="code">{command}</pre>
    </div>
  )
}

/** Proxmox shows Proxer only storages it has a right on: one that is there may still be missing here. */
function NoStorage() {
  return (
    <>
      <p>Proxer sees no storage that may hold backups.</p>
      <StorageSteps />
    </>
  )
}

function StorageSteps() {
  const [name, setName] = useState('')
  const [found, setFound] = useState<{ storage: string; command: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const ask = async () => {
    setError(null)
    try { setFound({ storage: name, command: await api.storageCommand(name) }) } catch (e) { setError((e as Error).message) }
  }
  return (
    <ol className="plain-list">
      <li>In Proxmox, open Datacenter, Storage, choose a storage of the type Directory, NFS or SMB/CIFS, and add <strong>Backup</strong> to its content.</li>
      <li>Give Proxer the right to use it. Enter its ID to get the command.
        <form className="row gap center wrap" onSubmit={(e) => { e.preventDefault(); void ask() }}>
          <input className="mono" aria-label="ID of the storage in Proxmox" placeholder="nas-backup" value={name} onChange={(e) => setName(e.target.value.trim())} />
          <button type="submit" disabled={!name}>Show the command</button>
        </form>
        <ErrorBox error={error} />
        {found && <GrantCommand {...found} />}
      </li>
      <li>Press Refresh above.</li>
    </ol>
  )
}

/** The jobs that back up machines on a schedule, each with the machines it covers. */
function plansOf(machines: BackupMachine[]) {
  const plans = new Map<string, { id: string; name: string; schedules: string[]; machines: string[] }>()
  for (const m of machines) for (const j of m.jobs) {
    const p = plans.get(j.id) ?? { ...j, name: j.name || j.id, machines: [] }
    p.machines.push(m.name)
    plans.set(j.id, p)
  }
  return [...plans.values()].sort((a, b) => a.name.localeCompare(b.name))
}

function MachineRow({ m, open, test, onToggle, onRun, onTest, onRestore }: { m: BackupMachine; open: boolean; test?: RestoreTestBrief; onToggle: () => void; onRun?: () => void; onTest?: () => void; onRestore?: (backup?: string) => void }) {
  const st = STATE[m.state]
  const entries: MenuEntry[] = [
    ...(onRun ? [{ label: 'Back up now', icon: 'play', note: 'Makes a new backup of this machine.', onPick: onRun }] : []),
    ...(onTest ? [{ label: 'Test the backup…', icon: 'check', note: 'Restores it as a copy without network, checks it and deletes it.', onPick: onTest }] : []),
    ...(onRestore ? [{ label: 'Restore…', icon: 'disc', note: 'Puts the machine back to one of its backups.', onPick: () => onRestore() }] : []),
  ]
  return (
    <Fragment>
      <tr>
        <td className="token"><a href={machineHref(m.name)}><strong>{m.name}</strong></a></td>
        <td><Badge tone={st.tone === 'none' ? 'neutral' : st.tone} title={st.help}>{st.word}</Badge>
          {m.state === 'none' && <div className="muted small">{m.server ? 'the backup server itself' : 'not on Proxmox yet'}</div>}</td>
        <td>{m.last && <><span title={when(m.last.time)}>{ago(m.last.time)}</span>{!!m.last.size && `, ${fmtBytes(m.last.size)}`}{m.last.verified === 'ok' && <span className="muted small"> · verified</span>}</>}</td>
        <td>{m.count > 0 && <button type="button" className="small" aria-expanded={open} onClick={onToggle}>{m.count} {m.count === 1 ? 'backup' : 'backups'}{open ? ' ▴' : ' ▾'}</button>}</td>
        <td className="small">{m.jobs.length ? m.jobs.map((j) => <div key={j.id}><a href={`#/jobs/def/${encodeURIComponent(j.id)}`}>{j.schedules.map(describeCron).join(', ')}</a></div>) : m.state === 'none' ? null : <span className="warn-text">no job</span>}</td>
        <td>{(m.count > 0 || test) && <LastTest test={test} />}</td>
        <td className="fold-menu">{entries.length > 0 && <RowMenu of={m.name} entries={entries} />}</td>
      </tr>
      {open && m.backups.length > 0 && (
        <tr className="backup-more">
          <td colSpan={7}>
            <ul className="backup-list" aria-label={`Backups of ${m.name}`}>
              {m.backups.map((b) => (
                <li key={b.volid}><span>{when(b.time)}</span><span className="muted">{b.size ? fmtBytes(b.size) : ''}</span><span className="muted">{b.storage}</span>
                  <span className={b.verified === 'failed' ? 'bad-text' : 'muted'}>{b.verified === 'ok' ? 'verified' : b.verified === 'failed' ? 'damaged' : 'not verified yet'}{b.protected ? ', protected' : ''}{b.notes && b.notes !== m.name ? `, ${b.notes.replace(`${m.name}: `, '')}` : ''}</span>
                  {onRestore && b.verified !== 'failed' && <button type="button" className="small" aria-label={`Restore the backup of ${when(b.time)}`} onClick={() => onRestore(b.volid)}>Restore…</button>}</li>
              ))}
            </ul>
            {m.count > m.backups.length && <p className="muted small">The newest {m.backups.length} of {m.count}.</p>}
          </td>
        </tr>
      )}
    </Fragment>
  )
}

// --- the guided setup -----------------------------------------------------------------------------------
function Guide({ guide, canWrite, onRun, onJob }: { guide: BackupGuide; canWrite: boolean; onRun: (a: JobAction, target?: string | null) => void; onJob: (id: string) => void }) {
  const auto = guide.steps.filter((s) => ['nas', 'machine', 'server'].includes(s.id) && s.state !== 'done')
  const next = guide.steps.find((s) => s.state !== 'done')
  return (
    <Card title={`Setup of ${guide.name}`} actions={canWrite && guide.job && auto.length > 0 && <button className="primary" title="Runs the job. It can run again at any time." onClick={() => onJob(guide.job!)}><Icon name="play" />Build it</button>}>
      <p className="muted small">{guide.job && <>Built by the job <a href={`#/jobs/def/${encodeURIComponent(guide.job)}`}>{guide.job}</a>. </>}The first run can take up to an hour on hard disks. This page asks again every {POLL_MS / 1000} seconds. <DocsLink to="backupServer" /></p>
      <ol className="guide">
        {guide.steps.map((s) => (
          <li key={s.id}>
            <Led tone={STEP[s.state].tone} label={STEP[s.state].word} />
            <div className="grow">
              <strong>{s.title}</strong> <Badge>{s.where}</Badge> <span className="muted small">{STEP[s.state].word}</span>
              {s.note && <div className={s.state === 'error' ? 'small bad-text' : 'small muted'}>{s.note}</div>}
              {s.action?.kind === 'command' && s.state !== 'done' && <HostCommand command={s.action.command} secret={s.action.secret} canWrite={canWrite} />}
            </div>
            {canWrite && s.action?.kind === 'run' && s.state !== 'done' && (s === next || s.state === 'error') && !(guide.job && auto.includes(s) && s.state === 'todo') && (
              <button type="button" className={s.id === 'backup' ? 'small primary' : 'small'} onClick={() => { if (s.action?.kind === 'run') onRun(s.action.action, s.action.target) }}>{RUN_LABEL[s.action.action] ?? s.action.action}</button>
            )}
            {canWrite && s.action?.kind === 'job' && s.state !== 'done' && (s.state === 'error' || !guide.job) && (
              <button type="button" className="small" onClick={() => { if (s.action?.kind === 'job') onJob(s.action.job) }}>Run the job {s.action.job}</button>
            )}
            {s.action?.kind === 'link' && s.state !== 'done' && <a className="small accent" href={s.action.href}>Open</a>}
          </li>
        ))}
      </ol>
    </Card>
  )
}

/** The command only root on the Proxmox host can run, and the password it asks for. */
function HostCommand({ command, secret, canWrite }: { command: string; secret: string | null; canWrite: boolean }) {
  const [copied, setCopied] = useState<'command' | 'password' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const done = (what: 'command' | 'password') => { setCopied(what); window.setTimeout(() => setCopied(null), 1500) }
  const password = async () => {
    setError(null)
    try { await copyText((await api.revealSecret(secret!)).value); done('password') } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="stack tight host-command">
      <pre className="code">{command}</pre>
      <div className="row gap center wrap">
        <button type="button" className="small" onClick={() => copyText(command).then(() => done('command')).catch((e) => setError((e as Error).message))}><Icon name={copied === 'command' ? 'check' : 'copy'} size={13} />{copied === 'command' ? 'Copied' : '1. Copy the command'}</button>
        {secret && canWrite && <button type="button" className="small" title={`The value of the secret ${secret}. The command asks for it.`} onClick={password}><Icon name={copied === 'password' ? 'check' : 'copy'} size={13} />{copied === 'password' ? 'Copied' : '2. Copy the password'}</button>}
        <span className="muted small">It lets Proxer back up its own machines and adds the backup server as a storage.</span>
      </div>
      {error && <span className="bad-text small" role="alert">{error}</span>}
    </div>
  )
}

const CIDR = /^\d{1,3}(\.\d{1,3}){3}\/\d{1,2}$/
const MACHINE = { cores: 2, memory: 4, disk: 32 }  // SetupMachine in backups_api.py

/** The guided setup. It asks along the way of a backup (where it lies, which machine takes it, when it is made), and
 *  shows next to it what will happen where before anything does. `onDone`: the job, and whether to start it now. */
export function SetupForm({ nas, place, onCancel, onDone }: { nas: BackupSetup['nas']; place: BackupSetup['place']; onCancel: () => void; onDone: (job: string, start: boolean) => void }) {
  const [where, setWhere] = useState<'nas' | 'nfs'>(nas.length ? 'nas' : 'nfs')
  const [conn, setConn] = useState(nas[0]?.id ?? '')
  const [dataset, setDataset] = useState(nas[0]?.pools[0] ? `${nas[0].pools[0]}/pbs` : '')
  const [quota, setQuota] = useState('')
  const [nfs, setNfs] = useState('')
  const [name, setName] = useState('pbs')
  const [address, setAddress] = useState('')
  const [gateway, setGateway] = useState('')
  const [node, setNode] = useState('')
  const [storage, setStorage] = useState('')
  const [schedule, setSchedule] = useState('0 2 * * *')
  const [keep, setKeep] = useState<PbsKeep>(KEEP_DEFAULT)
  const [saving, setSaving] = useState<'build' | 'save' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [nodes, setNodes] = useState<NodesInfo | null>(null)
  useEffect(() => { api.nodes().then(setNodes).catch(() => {}) }, [])  // without them the defaults are used
  const ready = !!name && CIDR.test(address) && !!schedule && (where === 'nas' ? !!conn && /^[^/\s]+\/\S+$/.test(dataset) : /^[^\s:]+:\/\S+$/.test(nfs)) && KEEP.some(([k]) => keep[k] > 0)
  const pickNas = (id: string) => {
    const n = nas.find((x) => x.id === id)
    setConn(id)
    if (n?.pools[0]) setDataset(`${n.pools[0]}/pbs`)
  }
  const save = async (start: boolean) => {
    if (!ready || saving) return
    setSaving(start ? 'build' : 'save'); setError(null)
    const body: BackupSetupIn = {
      machine: { name, address, gateway: gateway || null, ...(node && { node }), ...(storage && { storage }) }, schedule, keep,
      ...(where === 'nas' ? { nas: conn, dataset, quota_gib: quota ? Number(quota) : null } : { nfs }),
    }
    try { onDone((await api.createBackupSetup(body)).job, start) } catch (e) { setError((e as Error).message); setSaving(null) }
  }
  const names = (nodes?.nodes ?? []).map((n) => String(n.node ?? '')).filter(Boolean).sort()
  // Proxmox tells the storages of the default node only
  const disks = !node || node === place.node ? (nodes?.storages ?? []).filter((s) => String(s.content ?? '').includes('images')).map((s) => s.storage) : []
  const nasName = nas.find((n) => n.id === conn)?.name ?? conn
  const ip = address.split('/')[0]
  const share = where === 'nas' ? `/mnt/${dataset || '…'}` : nfs || '…'
  return (
    <Card title="Set up a backup server">
      <form className="form setup-form" onSubmit={(e) => { e.preventDefault(); void save(true) }}>
        <ErrorBox error={error} />
        <p className="muted">The <strong>backup server</strong> is a new VM on Proxmox. It writes the backups to your <strong>NAS</strong>. <DocsLink to="backupServer" /></p>
        <div className="setup-cols">
          <div className="stack">
            <section className="stack tight" aria-labelledby="setup-1">
              <h3 id="setup-1">1. On the NAS: a share for the backups</h3>
              <label className="setup-choice"><input type="radio" name="where" checked={where === 'nas'} disabled={!nas.length} onChange={() => setWhere('nas')} />
                <span><strong>Create a new share on TrueNAS</strong><span className="muted small">Proxer creates the dataset and a share only the backup server may mount.{!nas.length && <> For this, <a href="#/integrations/new/truenas">connect TrueNAS</a> first.</>}</span></span></label>
              <label className="setup-choice"><input type="radio" name="where" checked={where === 'nfs'} onChange={() => setWhere('nfs')} />
                <span><strong>Use an NFS share that exists</strong><span className="muted small">Proxer changes nothing on the NAS.</span></span></label>
              {where === 'nas' ? (
                <div className="row gap wrap">
                  {nas.length > 1 && <Field label="NAS"><select value={conn} onChange={(e) => pickNas(e.target.value)}>{nas.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}</select></Field>}
                  <Field label="Name of the new dataset" hint="Pool and name. The dataset of an earlier backup server works too: its backups are taken over."><input className="mono" value={dataset} placeholder="tank/pbs" onChange={(e) => setDataset(e.target.value.trim())} /></Field>
                  <Field label="At most (GiB)" hint="Empty = as much as the pool has"><input className="num" type="number" min={10} value={quota} onChange={(e) => setQuota(e.target.value)} /></Field>
                </div>
              ) : (
                <Field label="Address of the share" hint="Server and path. It has to be empty and let root of the backup server write (no root squash).">
                  <input className="mono" value={nfs} placeholder="nas.lab:/mnt/tank/pbs" onChange={(e) => setNfs(e.target.value.trim())} />
                </Field>
              )}
            </section>
            <section className="stack tight" aria-labelledby="setup-2">
              <h3 id="setup-2">2. On Proxmox: the machine of the backup server</h3>
              <p className="muted small">{MACHINE.cores} cores, {MACHINE.memory} GB memory, {MACHINE.disk} GB disk, Debian 13.</p>
              <div className="row gap wrap">
                <Field label="Name"><input className="mono" value={name} onChange={(e) => setName(e.target.value.trim().toLowerCase())} /></Field>
                <Field label="Fixed address" hint="A free one, with the prefix length"><input className="mono" value={address} placeholder="192.168.1.50/24" onChange={(e) => setAddress(e.target.value.trim())} /></Field>
                <Field label="Gateway"><input className="mono" value={gateway} placeholder="192.168.1.1" onChange={(e) => setGateway(e.target.value.trim())} /></Field>
              </div>
              <div className="row gap wrap">
                {names.length > 1 && <Field label="Proxmox node"><select value={node || place.node} onChange={(e) => { setNode(e.target.value === place.node ? '' : e.target.value); setStorage('') }}>{names.map((n) => <option key={n}>{n}</option>)}</select></Field>}
                {!!node && node !== place.node && <Field label="Storage of its disk" hint={`On ${node}. Empty = ${place.storage}`}><input className="mono" value={storage} placeholder={place.storage} onChange={(e) => setStorage(e.target.value.trim())} /></Field>}
                {disks.length > 1 && <Field label="Storage of its disk" hint="Only for the system. The backups go to the NAS."><select value={storage || place.storage} onChange={(e) => setStorage(e.target.value === place.storage ? '' : e.target.value)}>{[...new Set([place.storage, ...disks])].map((s) => <option key={s}>{s}</option>)}</select></Field>}
              </div>
            </section>
            <section className="stack tight" aria-labelledby="setup-3">
              <h3 id="setup-3">3. The backups</h3>
              <Field label="When all machines are backed up" hint={`Cron: ${describeCron(schedule)}`}><input className="mono" value={schedule} onChange={(e) => setSchedule(e.target.value)} /></Field>
              <KeepFields value={keep} onChange={setKeep} />
            </section>
          </div>
          <aside className="setup-plan" aria-labelledby="setup-plan">
            <h3 id="setup-plan">What will happen</h3>
            <PlanPart title="Job backup-setup" when="once, when you start it">
              {!place.image_ready && <PlanLine where="Proxmox">Builds the template Debian 13</PlanLine>}
              {where === 'nas'
                ? <PlanLine where="NAS">Creates <code>{share}</code> on {nasName} with an NFS share only {ip || name} may mount</PlanLine>
                : <PlanLine where="NAS">Nothing. <code>{share}</code> has to be there</PlanLine>}
              <PlanLine where="Proxmox">Creates the VM <strong>{name || '…'}</strong> on the node {node || place.node}, disk on {storage || place.storage}</PlanLine>
              <PlanLine where={name || 'pbs'}>Installs Proxmox Backup Server and mounts the share</PlanLine>
              <PlanLine where={name || 'pbs'}>Keeps {keepText(keep) || 'nothing yet'} per machine</PlanLine>
            </PlanPart>
            <PlanPart title="You" when="once, after that">
              <PlanLine where="Proxmox">One command as root in the shell of the host. This page shows it when it is time</PlanLine>
            </PlanPart>
            <PlanPart title="Job backup-machines" when={describeCron(schedule)}>
              <PlanLine where="Proxmox">Backs up all machines to {name || 'pbs'}</PlanLine>
            </PlanPart>
            <p className="muted small">To change it later, edit the two jobs under Jobs.</p>
          </aside>
        </div>
        <div className="row gap wrap center">
          <button className="primary" disabled={!ready || !!saving}>{saving === 'build' ? 'Starting…' : 'Create and start now'}</button>
          <button type="button" disabled={!ready || !!saving} title="Nothing is created on Proxmox or the NAS until you run the job." onClick={() => save(false)}>{saving === 'save' ? 'Saving…' : 'Create the jobs only'}</button>
          <button type="button" onClick={onCancel}>Cancel</button>
        </div>
      </form>
    </Card>
  )
}

function PlanPart({ title, when: at, children }: { title: string; when: string; children: ReactNode }) {
  return <div><div><strong>{title}</strong> <span className="muted small">{at}</span></div><ol>{children}</ol></div>
}
const PlanLine = ({ where, children }: { where: string; children: ReactNode }) => <li><Badge>{where}</Badge><span>{children}</span></li>

/** How many backups of each machine stay: of the newest, and one per day, week, month and year. */
export function KeepFields({ value, onChange }: { value: PbsKeep; onChange: (k: PbsKeep) => void }) {
  return (
    <fieldset className="hub-choice plain">
      <legend>Backups to keep of each machine</legend>
      <div className="row gap wrap">
        {KEEP.map(([k, word]) => (
          <Field key={k} label={word[0].toUpperCase() + word.slice(1)}><input className="num" type="number" min={0} max={1000} value={value[k]} onChange={(e) => onChange({ ...value, [k]: Math.max(0, Math.floor(Number(e.target.value) || 0)) })} /></Field>
        ))}
      </div>
      <p className="muted small">One backup for each of the last {KEEP.filter(([k]) => value[k] > 0 && k !== 'last').map(([k, w]) => `${value[k]} ${w}`).join(', ') || 'days: none'}{value.last > 0 ? `, and the ${value.last} newest` : ''}.</p>
    </fieldset>
  )
}

// --- the backup server ------------------------------------------------------------------------------------
const runText = (r: PbsRun | null) => (!r ? 'not set up' : `${r.state ? (r.state === 'OK' ? 'last run ok' : `last run: ${r.state}`) : 'has not run yet'}${r.ended ? `, ${ago(r.ended)}` : ''}${r.next ? ` · next ${when(r.next)}` : ''}`)
const runTone = (r: PbsRun | null): Tone | 'none' => (!r || !r.state ? 'none' : r.state === 'OK' ? 'ok' : r.state.startsWith('WARNINGS') ? 'warn' : 'bad')

function Server({ id, name, endpoint, machine, onRun }: BackupOverview['connections'][number] & { onRun?: (action: 'pbs-check' | 'pbs-apply') => void }) {
  const [data, setData] = useState<BackupServer | null>(null)
  const [conn, setConn] = useState<{ enabled: boolean } | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api.backupServer(id).then(setData).catch((e) => setError((e as Error).message))
    api.integration(id).then((d) => setConn({ enabled: d.enabled })).catch(() => {})
  }, [id])
  const ds = data?.datastore
  const pct = ds?.total && ds.used != null ? Math.round((ds.used / ds.total) * 100) : null
  const open = data?.report ? data.report.counts.create + data.report.counts.update + data.report.counts.conflict : 0
  return (
    <Card title={name} className="backup-server" actions={<span className="row gap center wrap">
      {onRun && conn?.enabled && <>
        <button title="Compare retention, garbage collection and verification on the backup server with this connection. Changes nothing." onClick={() => onRun('pbs-check')}><Icon name="eye" />Check</button>
        <button title="Set retention, garbage collection and verification on the backup server. Removes no backup itself." onClick={() => onRun('pbs-apply')}><Icon name="play" />Apply</button>
      </>}
      <a className="btn-link" href={endpoint} target="_blank" rel="noreferrer">Web interface</a><a className="btn-link" href={`#/integrations/${encodeURIComponent(id)}`}>Connection</a></span>}>
      {error && <p className="status-line bad-text"><Led tone="bad" />{error}</p>}
      {!data && !error && <p className="muted" role="status">Reading the backup server…</p>}
      {data && ds && (
        <div className="stack tight">
          <p className="muted small">Proxmox Backup Server {data.version}{machine && <> on <a href={machineHref(machine)}>{machine}</a></>}{data.node.uptime ? ` · up ${fmtUptime(data.node.uptime)}` : ''}</p>
          {pct != null && <Meter label={`Datastore ${ds.name}`} value={pct} text={`${fmtBytes(ds.used!)} of ${fmtBytes(ds.total!)} (${pct}%)`} hot={pct >= DISK_FULL} />}
          <dl className="facts wide">
            <dt>Kept per machine</dt><dd>{keepText(data.keep)} <span className="muted small">set in {data.rules_job ? <>the job <a href={`#/jobs/def/${encodeURIComponent(data.rules_job)}`}>{data.rules_job}</a></> : <>the <a href={`#/integrations/${encodeURIComponent(id)}`}>connection</a></>}</span></dd>
            <dt>Deduplication</dt><dd>{ds.dedup ? `${ds.dedup.toFixed(1)}×: ${fmtBytes(ds.data)} of backups in ${fmtBytes(ds.stored)}` : 'known after the first garbage collection'}</dd>
            {([['prune', 'Retention'], ['gc', 'Garbage collection'], ['verify', 'Verification']] as const).map(([k, label]) => (
              <Fragment key={k}><dt>{label}</dt><dd className="row gap center"><Led tone={runTone(data.runs[k])} /><span>{runText(data.runs[k])}</span></dd></Fragment>
            ))}
          </dl>
          {open > 0 && data.report && <p className="warn-text small">{data.report.items.filter((i) => !['ok', 'foreign'].includes(i.status)).map((i) => i.note || `${i.kind} ${i.key} differs from the connection`).join('; ')}</p>}
        </div>
      )}
    </Card>
  )
}
