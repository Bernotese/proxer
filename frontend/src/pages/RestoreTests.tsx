import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { copyText } from '../copy'
import { Badge, Card, CodeBlock, ErrorBox, Field, Led, Modal, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { go } from '../router'
import type { JobDef, JobDefOut, RestoreLook, RestoreTest, RestoreTestBrief, RestoreTestList } from '../types'
import { ago, describeCron, duration, when } from './jobUtils'

const POLL_MS = 5000
const JOB_ID = 'restore-test'
const HOLD = [0, 15, 30, 60]

const RESULT: Record<NonNullable<RestoreTestBrief['result']>, { tone: Tone; word: string; help: string }> = {
  passed: { tone: 'ok', word: 'passed', help: 'The copy started and everything that was asked is fine.' },
  partial: { tone: 'ok', word: 'passed, with gaps', help: 'Nothing failed, but some things cannot be checked in a copy without a network.' },
  failed: { tone: 'bad', word: 'failed', help: 'The backup cannot be restored, or something in the copy does not work.' },
  error: { tone: 'warn', word: 'not carried out', help: 'The test could not run. That says nothing about the backup.' },
}
const STATUS: Record<string, { tone: Tone; word: string }> = {
  ok: { tone: 'ok', word: 'fine' }, failed: { tone: 'bad', word: 'failed' }, skipped: { tone: 'off', word: 'not checked' }, running: { tone: 'busy', word: 'running' },
}
const LOOKS: { id: RestoreLook; label: string; name?: string }[] = [
  { id: 'services', label: 'Services' }, { id: 'log', label: 'Log', name: 'Service (empty = every warning)' }, { id: 'disks', label: 'Disks' }, { id: 'ports', label: 'Open ports' },
  { id: 'docker', label: 'Containers' }, { id: 'container-log', label: 'Log of a container', name: 'Container' }, { id: 'files', label: 'Files in a folder', name: 'Folder' },
]
const testHref = (id: string) => `#/backups/test/${encodeURIComponent(id)}`

export function ResultBadge({ test }: { test: RestoreTestBrief }) {
  const r = test.result && RESULT[test.result]
  return r ? <Badge tone={r.tone} title={r.help}>{r.word}</Badge> : <Badge tone="busy">running</Badge>
}

/** The newest test of a machine, as a link to its report. */
export function LastTest({ test }: { test?: RestoreTestBrief }) {
  return test ? <><a href={testHref(test.id)}><ResultBadge test={test} /></a> <span className="muted small" title={when(test.started)}>{ago(test.started)}</span></> : <span className="muted small">never tested</span>
}

/** The command root runs once on the Proxmox host. It is long, so it stays closed until asked for. */
function Network({ problem, command }: { problem: string; command: string | null }) {
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const copy = () => copyText(command!).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 1500) }).catch((e) => setError((e as Error).message))
  return (
    <div className="stack tight host-command">
      <p className="status-line warn-text"><Led tone="warn" />No test can run yet: {problem}</p>
      {command && <>
        <p className="muted small">The copy of a machine needs a network that leads nowhere. Run this once as root in the shell of the Proxmox host. It adds the bridge <code>vmbrtest</code> without a port and without an address, and gives Proxer’s container a card on it.</p>
        <div className="row gap center wrap"><button type="button" className="small" onClick={copy}><Icon name={copied ? 'check' : 'copy'} size={13} />{copied ? 'Copied' : 'Copy the command'}</button></div>
        <details><summary className="small">Show the command</summary><CodeBlock code={command} /></details>
      </>}
      {error && <span className="bad-text small" role="alert">{error}</span>}
    </div>
  )
}

const newJob = (): JobDef => ({
  id: JOB_ID, name: 'Restore test', description: 'Restores the newest backup of two machines as isolated copies, checks them and deletes them.', enabled: true,
  stages: [{ name: 'Test', steps: [{ name: 'Two machines', action: 'restore-test', hosts: { all: true, names: [], tags: [], exclude: [] }, modules: null, target: null, options: { count: 2 }, continue_on_error: false }] }],
  triggers: { schedules: ['0 4 * * 0'], api: false }, notify: { discord: null, channels: [] }, params: {},
})
const tests = (j: JobDef) => j.stages.some((s) => s.steps.some((x) => x.action === 'restore-test'))

/** Off until somebody switches it on: a job of its own, which can be changed like every other one. */
function Schedule({ canWrite }: { canWrite: boolean }) {
  const [jobs, setJobs] = useState<JobDefOut[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => api.jobDefs().then((r) => setJobs(r.jobs)).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { void load() }, [load])
  if (!jobs) return error ? <ErrorBox error={error} /> : null
  const mine = jobs.map((j) => j.job).filter((j) => tests(j) && j.triggers.schedules.length > 0)
  const active = mine.filter((j) => j.enabled)
  // a job with the id of the switch that somebody turned into something else is not touched
  const taken = jobs.some((j) => j.job.id === JOB_ID && !mine.includes(j.job))
  const toggle = async (on: boolean) => {
    setBusy(true); setError(null)
    try {
      const change = on ? (mine.length ? [mine.find((j) => j.id === JOB_ID) ?? mine[0]] : [newJob()]) : active
      for (const j of change) await api.saveJobDef({ ...j, enabled: on })
      await load()
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const shown = active.length ? active : mine
  return (
    <div className="stack tight">
      <label className="check"><input type="checkbox" checked={active.length > 0} disabled={!canWrite || busy || (taken && !mine.length)} onChange={(e) => void toggle(e.target.checked)} /> Test backups on a schedule</label>
      <p className="muted small">
        {shown.length > 0 ? shown.map((j, i) => <span key={j.id}>{i > 0 && ', '}<a href={`#/jobs/def/${encodeURIComponent(j.id)}`}>{j.name || j.id}</a> {j.triggers.schedules.map(describeCron).join(', ')}</span>)
          : taken ? <>The job <a href={`#/jobs/def/${JOB_ID}`}>{JOB_ID}</a> has no restore test on a schedule. Add one there.</>
            : 'Two machines every Sunday at 04:00, those that have waited longest for a test. You can change the job afterwards.'}
      </p>
      <ErrorBox error={error} />
    </div>
  )
}

export function RestoreTestsCard({ data, canWrite, limited, onTest }: { data: RestoreTestList; canWrite: boolean; limited: boolean; onTest?: () => void }) {
  const [all, setAll] = useState(false)
  const rows = all ? data.tests : data.tests.slice(0, 6)
  return (
    <Card title="Restore tests" actions={onTest && !data.network && <button type="button" onClick={onTest}>Test a backup…</button>}>
      <p className="muted small">A test restores the newest backup as a copy without a network, starts it, checks it, writes a report and deletes the copy. The machine itself keeps running.</p>
      {data.network && <Network problem={data.network} command={data.command} />}
      {!limited && <Schedule canWrite={canWrite} />}
      {rows.length > 0 && (
        <table className="table fold">
          <thead><tr><th>Machine</th><th>Result</th><th>Tested</th><th>Backup of</th><th>Ready after</th></tr></thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.id}>
                <td className="token"><a href={testHref(t.id)}><strong>{t.machine}</strong></a></td>
                <td><ResultBadge test={t} />{t.state === 'held' && <div className="muted small">copy kept until {when(t.hold_until)}</div>}{t.leftover && <div className="small warn-text">the copy is still there</div>}</td>
                <td><span title={when(t.started)}>{ago(t.started)}</span></td>
                <td className="small">{t.backup_time ? when(t.backup_time) : ''}</td>
                <td className="small">{t.ready_seconds != null ? duration(0.001, t.ready_seconds) : ''}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data.tests.length > 6 && <button type="button" className="small" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${data.tests.length}`}</button>}
    </Card>
  )
}

export function TestDialog({ machines, machine, onClose }: { machines: string[]; machine?: string; onClose: () => void }) {
  const [name, setName] = useState(machine ?? machines[0] ?? '')
  const [hold, setHold] = useState(0)
  const [memory, setMemory] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const start = async () => {
    setBusy(true); setError(null)
    try {
      const job = await api.startJob('restore-test', name, { ...(hold ? { hold_min: hold } : {}), ...(memory ? { memory_mb: Number(memory) } : {}) })
      go(`/jobs/${job.id}`)
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Modal title="Test a backup" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void start() }}>
        <Field label="Machine"><select value={name} onChange={(e) => setName(e.target.value)}>{machines.map((m) => <option key={m}>{m}</option>)}</select></Field>
        <Field label="Afterwards" hint="A copy that is kept can be looked at, read-only, from its report or by an agent.">
          <select value={hold} onChange={(e) => setHold(Number(e.target.value))}>{HOLD.map((h) => <option key={h} value={h}>{h ? `Keep the copy for ${h} minutes` : 'Delete the copy'}</option>)}</select>
        </Field>
        <Field label="Memory of the copy (MB)" hint="Empty = as much as the machine has. Less helps when the Proxmox host is full.">
          <input type="number" min={128} value={memory} onChange={(e) => setMemory(e.target.value)} />
        </Field>
        <p className="muted small">It takes as long as reading the whole backup. Other runs wait meanwhile.</p>
        <ErrorBox error={error} />
        <div className="row gap modal-foot"><button type="button" onClick={onClose}>Cancel</button><button className="primary" disabled={busy || !name}><Icon name="play" />Start the test</button></div>
      </form>
    </Modal>
  )
}

/** One report: #/backups/test/<id> */
export function RestoreReport({ id }: { id: string }) {
  const { can } = useRole()
  const [rep, setRep] = useState<RestoreTest | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [copied, setCopied] = useState(false)
  const load = useCallback(() => api.restoreTest(id).then((r) => { setRep(r); setError(null) }).catch((e) => setError((e as Error).message)), [id])
  useEffect(() => { void load() }, [load])
  const open = !!rep && rep.state !== 'done'
  useEffect(() => {
    if (!open) return
    const t = window.setInterval(() => { if (!document.hidden) void load() }, POLL_MS)
    return () => window.clearInterval(t)
  }, [open, load])
  const act = async (what: () => Promise<unknown>) => {
    setBusy(true); setError(null)
    try { await what(); await load() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const back = <a className="muted small" href="#/backups">← Backups</a>
  if (!rep) return <><header className="page-head"><div>{back}<h1>Restore test</h1></div></header><ErrorBox error={error} /></>
  const mayRun = can(rep.machine)
  const copy = () => copyText(rep.markdown).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 1500) }).catch((e) => setError((e as Error).message))
  return (
    <>
      <header className="page-head">
        <div>
          {back}
          <h1>Restore test of {rep.machine}</h1>
          <p><ResultBadge test={rep} /> {rep.summary}</p>
        </div>
        <div className="row gap">
          <button onClick={copy}><Icon name={copied ? 'check' : 'copy'} />{copied ? 'Copied' : 'Copy as Markdown'}</button>
          {mayRun && rep.state === 'held' && <button className="primary" disabled={busy} onClick={() => void act(() => api.finishRestoreTest(id))}>Delete the copy now</button>}
        </div>
      </header>
      <ErrorBox error={error} />
      <div className="stack">
        {rep.leftover && <p className="status-line warn-text"><Led tone="warn" />The copy{rep.copy ? ` (VM ID ${rep.copy.vmid})` : ''} is still on Proxmox: {rep.leftover}{rep.state === 'cleanup' ? '. Proxer tries again.' : ''}</p>}
        <Card title="Facts">
          <dl className="facts wide">
            <dt>Machine</dt><dd><a href={machineHref(rep.machine)}>{rep.machine}</a></dd>
            {rep.backup && <><dt>Backup</dt><dd>{when(rep.backup.time)} on {rep.backup.storage}</dd></>}
            <dt>Tested</dt><dd>{when(rep.started)}{rep.finished ? `, took ${duration(rep.started, rep.finished)}` : ''}{rep.actor ? `, started by ${rep.actor}` : ''}{rep.job && <>, <a href={`#/jobs/${rep.job}`}>its run</a></>}</dd>
            {rep.ready_seconds != null && <><dt>Ready to use after</dt><dd>{duration(0.001, rep.ready_seconds)}, counted from the start of the restore</dd></>}
            {rep.missing_disks.length > 0 && <><dt>Not in the backup</dt><dd className="warn-text">{rep.missing_disks.join(', ')}</dd></>}
          </dl>
        </Card>
        {rep.state === 'held' && mayRun && <Look id={id} until={rep.hold_until} />}
        {rep.checks.length > 0 && <Rows title="Checks" rows={rep.checks} />}
        {rep.steps.length > 0 && <Rows title="Steps" rows={rep.steps} />}
        {(rep.notes.length > 0 || mayRun) && (
          <Card title="Notes">
            {rep.notes.length > 0 && <ul className="nas-alerts">{rep.notes.map((n, i) => <li key={i}><span><strong>{n.author}</strong> <span className="muted small">{when(n.time)}</span><br />{n.text}</span></li>)}</ul>}
            {mayRun && (
              <form className="stack tight" onSubmit={(e) => { e.preventDefault(); void act(async () => { await api.addRestoreNote(id, note.trim()); setNote('') }) }}>
                <Field label="Add a note" hint="It stands next to the measured result and does not change it."><textarea rows={2} maxLength={4000} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
                <div><button disabled={busy || !note.trim()}>Add</button></div>
              </form>
            )}
          </Card>
        )}
      </div>
    </>
  )
}

function Rows({ title, rows }: { title: string; rows: { name: string; status: string; detail: string; seconds?: number }[] }) {
  return (
    <Card title={title}>
      <table className="table fold">
        <thead><tr><th>Name</th><th>State</th><th>Detail</th></tr></thead>
        <tbody>{rows.map((r, i) => {
          const s = STATUS[r.status] ?? STATUS.running
          return <tr key={i}><td className="token">{r.name}</td><td><Badge tone={s.tone}>{s.word}</Badge></td><td className="small">{r.detail}{r.seconds ? <span className="muted">{r.detail && ', '}{duration(0.001, r.seconds)}</span> : null}</td></tr>
        })}</tbody>
      </table>
    </Card>
  )
}

/** Fixed questions to a copy that was kept. There is no shell in it. */
function Look({ id, until }: { id: string; until: number | null }) {
  const [what, setWhat] = useState<RestoreLook>('services')
  const [name, setName] = useState('')
  const [text, setText] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const look = LOOKS.find((l) => l.id === what)!
  const needs = what === 'container-log' || what === 'files'
  const ask = async () => {
    setBusy(true); setError(null)
    try { setText((await api.lookAtCopy(id, { what, name: look.name ? name.trim() : '' })).text) } catch (e) { setText(null); setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Card title="Look into the copy" actions={<span className="muted small">kept until {when(until)}</span>}>
      <form className="row gap wrap look-form" onSubmit={(e) => { e.preventDefault(); void ask() }}>
        <Field label="Show"><select value={what} onChange={(e) => { setWhat(e.target.value as RestoreLook); setName(''); setText(null) }}>{LOOKS.map((l) => <option key={l.id} value={l.id}>{l.label}</option>)}</select></Field>
        {look.name && <Field label={look.name}><input className="mono" value={name} placeholder={what === 'files' ? '/srv' : ''} onChange={(e) => setName(e.target.value)} /></Field>}
        <button disabled={busy || (needs && !name.trim())}>{busy ? 'Reading…' : 'Show'}</button>
      </form>
      <ErrorBox error={error} />
      {text != null && (text.trim() ? <CodeBlock code={text} /> : <p className="muted small">Nothing there.</p>)}
    </Card>
  )
}
