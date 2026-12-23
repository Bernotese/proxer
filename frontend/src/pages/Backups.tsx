import { Fragment, useCallback, useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { copyText } from '../copy'
import { Meter, fmtBytes, fmtUptime } from '../components/LiveStatus'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import { Badge, Card, Empty, ErrorBox, Field, Led, ReadOnlyNote, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { go } from '../router'
import type { BackupGuide, BackupMachine, BackupOverview, BackupServer, BackupSetup, BackupSetupIn, BackupState, BackupStep, JobAction, PbsKeep, PbsRun, RestoreTestBrief, RestoreTestList } from '../types'
import { ago, describeCron, when } from './jobUtils'
import OwnBackupCard from './OwnBackup'
import { RestoreDialog } from './RestoreDialog'
import { LastTest, RestoreTestsCard, TestDialog } from './RestoreTests'

/** What a machine's backups are worth, in the lamps and words of the UI. */
const STATE: Record<BackupState, { tone: Tone | 'none'; word: string; help: string }> = {
  ok: { tone: 'ok', word: 'backed up', help: 'The newest backup is recent enough.' },
  overdue: { tone: 'warn', word: 'overdue', help: 'The newest backup is older than the connection allows.' },
  failed: { tone: 'bad', word: 'damaged', help: 'The newest backup did not pass the verification of the backup server.' },
  missing: { tone: 'bad', word: 'no backup', help: 'No backup on any storage Proxer can see.' },
  unknown: { tone: 'none', word: 'unknown', help: 'A backup storage could not be read, or there is none.' },
  none: { tone: 'off', word: 'not needed', help: 'Nothing to back up.' },
}
const STEP: Record<BackupStep['state'], { tone: Tone | 'none'; word: string }> = {
  done: { tone: 'ok', word: 'done' }, todo: { tone: 'warn', word: 'to do' }, waiting: { tone: 'none', word: 'waiting' }, error: { tone: 'bad', word: 'problem' },
}
const RUN_LABEL: Partial<Record<JobAction, string>> = { 'nas-apply': 'Create on the NAS', deploy: 'Create the machine', 'pbs-apply': 'Set it up', 'vm-backup': 'Back up all machines now' }
const KEEP: [keyof PbsKeep, string][] = [['last', 'newest'], ['daily', 'days'], ['weekly', 'weeks'], ['monthly', 'months'], ['yearly', 'years']]
const KEEP_DEFAULT: PbsKeep = { last: 0, daily: 7, weekly: 4, monthly: 3, yearly: 0 }
const POLL_MS = 15000
/** What needs somebody comes first. */
const ORDER: BackupState[] = ['failed', 'missing', 'overdue', 'unknown', 'ok', 'none']
const keepText = (k: PbsKeep) => KEEP.filter(([n]) => k[n] > 0).map(([n, w]) => `${k[n]} ${w}`).join(', ')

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

  const run = async (action: JobAction, target?: string | null) => {
    setError(null)
    try { const job = await api.startJob(action, target); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const runJob = async (id: string) => {
    setError(null)
    try { const job = await api.runJobDef(id); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  const connected = !!data?.connections.length
  const machines = [...(data?.machines ?? [])].sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || a.name.localeCompare(b.name))
  const plans = plansOf(machines)
  const count = (s: BackupState) => machines.filter((m) => m.state === s).length
  const bad = count('missing') + count('failed') + count('overdue')
  const testable = tests && !tests.network ? machines.filter((m) => m.count > 0 && !m.server && can(m.name)).map((m) => m.name) : []
  // a test that was not carried out says nothing about the backup: the one before it still counts
  const lastTest = (name: string) => {
    const own = tests?.tests.filter((t) => t.machine === name) ?? []
    return own.find((t) => t.result !== 'error') ?? own[0]
  }
  const nothing = !!setup && setup.setups.length === 0

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Backups</h1>
          <p>Backups of whole machines, made by Proxmox and kept on a Proxmox Backup Server. The backup server stores equal blocks once, so many backups need little space, and thins out old ones itself.</p>
        </div>
        <div className="row gap">
          <button disabled={loading} onClick={() => { setLoading(true); setAsked((n) => n + 1); void load(true) }}>{loading ? 'Reading…' : 'Refresh'}</button>
          {canWrite && connected && !unfinished && <button className="primary" title="Back up every machine now, one after the other" onClick={() => run('vm-backup')}><Icon name="play" />Back up all now</button>}
        </div>
      </header>
      <ErrorBox error={error} />
      {data?.error && <p className="status-line warn-text"><Led tone="warn" />Proxmox unavailable, the backups are unknown: {data.error}</p>}
      <div className="stack">
        {nothing && setup && (form
          ? <SetupForm nas={setup.nas} onCancel={() => setForm(false)} onDone={(job) => runJob(job)} />
          : (
            <Card>
              <Empty title="No backup server yet" action={canWrite ? <button className="primary" onClick={() => setForm(true)}>Set up a backup server…</button> : <ReadOnlyNote role={role} />}>
                Proxer creates a small machine with Proxmox Backup Server, a dataset for it on your NAS, the retention and a nightly job. Runs already? <a href="#/integrations/new">Connect it</a> instead.
              </Empty>
            </Card>
          ))}
        {setup?.setups.filter((s) => !s.done).map((s) => <Guide key={s.id} guide={s} canWrite={canWrite} onRun={run} onJob={runJob} />)}
        {data && machines.length > 0 && (
          <Card title="Machines" actions={<span className="muted small">{bad ? `${bad} without a good backup` : count('ok') ? 'all backed up' : ''}</span>}>
            <div>
              <table className="table fold">
                <thead><tr><th>Machine</th><th>State</th><th>Newest backup</th><th>Backups</th><th>Schedule</th><th>Restore test</th><th><span className="sr-only">Actions</span></th></tr></thead>
                <tbody>
                  {machines.map((m) => (
                    <MachineRow key={m.name} m={m} open={open === m.name} onToggle={() => setOpen(open === m.name ? null : m.name)}
                      test={lastTest(m.name)} onTest={testable.includes(m.name) ? () => setTesting(m.name) : undefined}
                      onRestore={can(m.name) && can(m.name, 'delete') && !m.server && m.backups.some((b) => b.verified !== 'failed') ? (backup) => setRestoring({ machine: m, backup }) : undefined}
                      onRun={can(m.name) && !m.server && m.vmid && data.storages.length + data.connections.length + (limited ? 1 : 0) > 0 ? () => run('vm-backup', m.name) : undefined} />
                  ))}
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
                    {' '}{p.machines.length === 1 ? p.machines[0] : `${p.machines.length} machines`}</span></span></li>
              ))}
            </ul>
          </Card>
        )}
        {tests && (tests.tests.length > 0 || machines.some((m) => m.count > 0)) && (
          <RestoreTestsCard data={tests} canWrite={canWrite} limited={limited} onTest={testable.length ? () => setTesting(true) : undefined} />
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
    <Card title={`Setup of ${guide.name}`} actions={canWrite && guide.job && auto.length > 0 && <button className="primary" title="Runs the job that builds everything Proxer can build itself. It can run again at any time." onClick={() => onJob(guide.job!)}><Icon name="play" />Build it</button>}>
      <p className="muted small">Every step is checked again every {POLL_MS / 1000} seconds. The first run takes a while: a new datastore starts with 65536 folders, which can take up to an hour on hard disks.</p>
      <ol className="guide">
        {guide.steps.map((s) => (
          <li key={s.id}>
            <Led tone={STEP[s.state].tone} label={STEP[s.state].word} />
            <div className="grow">
              <strong>{s.title}</strong> <span className="muted small">{STEP[s.state].word}</span>
              {s.note && <div className={s.state === 'error' ? 'small bad-text' : 'small muted'}>{s.note}</div>}
              {s.action?.kind === 'command' && s.state !== 'done' && <HostCommand command={s.action.command} secret={s.action.secret} canWrite={canWrite} />}
            </div>
            {canWrite && s.action?.kind === 'run' && s.state !== 'done' && (s === next || s.state === 'error') && !(guide.job && auto.includes(s) && s.state === 'todo') && (
              <button type="button" className={s.id === 'backup' ? 'small primary' : 'small'} onClick={() => { if (s.action?.kind === 'run') onRun(s.action.action, s.action.target) }}>{RUN_LABEL[s.action.action] ?? s.action.action}</button>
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
        <span className="muted small">It creates a role that may only make backups, gives it to Proxer for its own machines, and adds the backup server as a storage.</span>
      </div>
      {error && <span className="bad-text small" role="alert">{error}</span>}
    </div>
  )
}

const CIDR = /^\d{1,3}(\.\d{1,3}){3}\/\d{1,2}$/
export function SetupForm({ nas, onCancel, onDone }: { nas: BackupSetup['nas']; onCancel: () => void; onDone: (job: string) => void }) {
  const [where, setWhere] = useState<'nas' | 'nfs'>(nas.length ? 'nas' : 'nfs')
  const [conn, setConn] = useState(nas[0]?.id ?? '')
  const [dataset, setDataset] = useState(nas[0]?.pools[0] ? `${nas[0].pools[0]}/pbs` : '')
  const [quota, setQuota] = useState('')
  const [nfs, setNfs] = useState('')
  const [name, setName] = useState('pbs')
  const [address, setAddress] = useState('')
  const [gateway, setGateway] = useState('')
  const [schedule, setSchedule] = useState('0 2 * * *')
  const [keep, setKeep] = useState<PbsKeep>(KEEP_DEFAULT)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ready = !!name && CIDR.test(address) && !!schedule && (where === 'nas' ? !!conn && /^[^/\s]+\/\S+$/.test(dataset) : /^[^\s:]+:\/\S+$/.test(nfs)) && KEEP.some(([k]) => keep[k] > 0)
  const pickNas = (id: string) => {
    const n = nas.find((x) => x.id === id)
    setConn(id)
    if (n?.pools[0]) setDataset(`${n.pools[0]}/pbs`)
  }
  const save = async () => {
    setSaving(true); setError(null)
    const body: BackupSetupIn = {
      machine: { name, address, gateway: gateway || null }, schedule, keep,
      ...(where === 'nas' ? { nas: conn, dataset, quota_gib: quota ? Number(quota) : null } : { nfs }),
    }
    try { onDone((await api.createBackupSetup(body)).job) } catch (e) { setError((e as Error).message); setSaving(false) }
  }
  return (
    <Card title="Set up a backup server">
      <form className="form" onSubmit={(e) => { e.preventDefault(); if (ready && !saving) void save() }}>
        <ErrorBox error={error} />
        <fieldset className="hub-choice plain">
          <legend>Where the backups are stored</legend>
          <label className="check"><input type="radio" name="where" checked={where === 'nas'} disabled={!nas.length} onChange={() => setWhere('nas')} /> <span>On TrueNAS: Proxer creates the dataset and the NFS share{!nas.length && <> (<a href="#/integrations/new">connect TrueNAS</a> first)</>}</span></label>
          <label className="check"><input type="radio" name="where" checked={where === 'nfs'} onChange={() => setWhere('nfs')} /> An NFS share that is there already</label>
        </fieldset>
        {where === 'nas' ? (
          <div className="row gap wrap">
            <Field label="NAS"><select value={conn} onChange={(e) => pickNas(e.target.value)}>{nas.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}</select></Field>
            <Field label="Dataset" hint="Pool and name. A new, empty one, or the one of an earlier backup server: its backups are taken over."><input className="mono" value={dataset} placeholder="tank/pbs" onChange={(e) => setDataset(e.target.value.trim())} /></Field>
            <Field label="At most (GiB)" hint="Empty = as much as the pool has"><input className="num" type="number" min={10} value={quota} onChange={(e) => setQuota(e.target.value)} /></Field>
          </div>
        ) : (
          <Field label="NFS share" hint="It has to be empty and let root on the backup server write (no root squash).">
            <input className="mono" value={nfs} placeholder="nas.lab:/mnt/tank/pbs" onChange={(e) => setNfs(e.target.value.trim())} />
          </Field>
        )}
        <div className="row gap wrap">
          <Field label="Name of the machine" hint="A new machine: 2 cores, 4 GB, 32 GB disk, Debian 13"><input className="mono" value={name} onChange={(e) => setName(e.target.value.trim().toLowerCase())} /></Field>
          <Field label="Fixed address" hint="With the prefix length. The NAS lets only this address in."><input className="mono" value={address} placeholder="192.168.1.50/24" onChange={(e) => setAddress(e.target.value.trim())} /></Field>
          <Field label="Gateway"><input className="mono" value={gateway} placeholder="192.168.1.1" onChange={(e) => setGateway(e.target.value.trim())} /></Field>
        </div>
        <Field label="Back up all machines" hint={`Cron: ${describeCron(schedule)}`}><input className="mono" value={schedule} onChange={(e) => setSchedule(e.target.value)} /></Field>
        <KeepFields value={keep} onChange={setKeep} />
        <p className="muted small">This writes the machine, the share, the connection and two jobs into the workspace and starts the first of them. One step stays for you: a command on the Proxmox host, which this page shows when it is time.</p>
        <div className="row gap">
          <button className="primary" disabled={!ready || saving}>{saving ? 'Starting…' : 'Set up'}</button>
          <button type="button" onClick={onCancel}>Cancel</button>
        </div>
      </form>
    </Card>
  )
}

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
  const [conn, setConn] = useState<{ enabled: boolean; keep: PbsKeep } | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api.backupServer(id).then(setData).catch((e) => setError((e as Error).message))
    api.integration(id).then((d) => setConn({ enabled: d.enabled, keep: { ...KEEP_DEFAULT, ...(d.config.keep as Partial<PbsKeep> | undefined) } })).catch(() => {})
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
          {pct != null && <Meter label={`Datastore ${ds.name}`} value={pct} text={`${fmtBytes(ds.used!)} of ${fmtBytes(ds.total!)} (${pct}%)`} />}
          <dl className="facts wide">
            {conn && <><dt>Kept per machine</dt><dd>{keepText(conn.keep)}</dd></>}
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
