import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ask } from '../components/Confirm'
import DocsLink from '../components/DocsLink'
import { api } from '../api'
import RolloutParts from '../components/RolloutParts'
import FitWarnings from '../components/FitWarnings'
import { Icon } from '../components/icons'
import FieldDiff, { FieldName } from '../components/FieldDiff'
import { Badge, Card, ErrorBox, Led, ReadOnlyNote, type Tone } from '../components/ui'
import { DeletionsWait, RolloutViews } from '../components/Views'
import { machineHref } from '../machines'
import { go, takeFlash } from '../router'
import { stamp } from '../time'
import { plural } from '../hub'
import { baseId, moduleLabel } from '../modules'
import { useRole } from '../me'
import type { Change, Job, JobAction, JobEvent, Rollout, RolloutGuest, RolloutStage } from '../types'
import { ago, runTitle, when } from './jobUtils'
import { destroyLines, replaceConfirms, replaceLines, destroyConfirms, NOT_READ } from './replaceConfirm'
import { commitText } from '../runWords'
import { driftReach, rollLabel, skipHints, takeRemoval } from './rolloutHints'

/** A run of the past in the words of this page: "Roll out (software only)", or "job run" for the run of a job. */
const runWord = (action: string) => (action === 'pipeline' ? 'job run' : runTitle({ action }))

/** The ways to roll out; the first is the usual one. Stages come from the API (`actions`). */
const ROLLS: { action: JobAction; title: string; text: string }[] = [
  { action: 'deploy', title: 'Everything', text: 'Changes the machines on Proxmox, then the software on them.' },
  { action: 'apply', title: 'Infrastructure only', text: 'Changes the machines on Proxmox. Nothing runs inside them.' },
  { action: 'configure', title: 'Software only', text: 'Changes the software on the running machines, nothing on Proxmox.' },
]
/** What can be compared without changing anything. They differ in what is compared, for which machines, and where the result is. */
const checksFor = (vm: string | undefined, machines: number | null): { action: JobAction; title: string; text: string }[] => [
  { action: 'check', title: `Software on ${vm ?? 'the machines'}`,
    text: 'Says what the modules would change. Proxmox is not compared.' },
  { action: 'drift', title: `Proxmox and software, ${driftReach(machines)}`,
    text: 'The drift check. The result is under Drift.' },
]

const STAGES: { id: RolloutStage; n: number; title: string; sub: string; icon: string }[] = [
  { id: 'spec', n: 1, title: 'Spec', sub: 'desired state in git', icon: 'commit' },
  { id: 'proxmox', n: 2, title: 'Proxmox', sub: 'VMs, disks, networks', icon: 'server' },
  { id: 'guests', n: 3, title: 'Guests', sub: 'software via modules', icon: 'modules' },
  { id: 'verify', n: 4, title: 'Verify', sub: 'drift check', icon: 'check' },
]

const KIND: Record<string, { sym: string; tone: Tone; word: string }> = {
  create: { sym: '+', tone: 'ok', word: 'create' },
  update: { sym: '~', tone: 'busy', word: 'change' },
  resize: { sym: '⇲', tone: 'busy', word: 'grow disk' },
  start: { sym: '▶', tone: 'ok', word: 'start' },
  stop: { sym: '■', tone: 'warn', word: 'stop' },
  replace: { sym: '↻', tone: 'bad', word: 'replace' },
  destroy: { sym: '−', tone: 'bad', word: 'destroy' },
  error: { sym: '!', tone: 'bad', word: 'error' },
  unmanaged: { sym: '○', tone: 'neutral', word: 'not managed' },
  missing: { sym: '?', tone: 'bad', word: 'missing' },
}
const kindOf = (k: string) => KIND[k] ?? { sym: '·', tone: 'neutral' as Tone, word: k }

const STARTING = 'Starting…'

type StageView = { tone: Tone | 'none'; headline: string; detail: string }

function stageViews(r: Rollout): Record<RolloutStage, StageView> {
  const s = r.spec
  const p = r.proxmox
  // 'unmanaged' (imported, no proxer tag yet) is a state, not something a run changes
  const nChanges = p.changes.filter((c) => c.kind !== 'unmanaged').length
  const bad = p.changes.some((c) => c.kind === 'error' || c.kind === 'destroy' || c.kind === 'replace')
  const runs = r.guests.vms.filter((g) => g.runs)
  const nMods = runs.reduce((n, g) => n + g.modules.length, 0)
  const v = r.verify
  return {
    spec: {
      tone: Object.keys(s.broken).length ? 'bad' : s.since_last_rollout.length ? 'busy' : 'ok',
      headline: s.last_rollout ? plural(s.since_last_rollout.length, 'new commit') : 'last rollout not known',
      detail: `${plural(s.vms, 'machine')}${s.head ? ` · ${s.head.hash}` : ''}`,
    },
    proxmox: {
      tone: p.error ? 'bad' : bad ? 'bad' : nChanges ? 'busy' : 'ok',
      headline: p.error ? 'Proxmox not reachable' : nChanges ? plural(nChanges, 'change') : 'up to date',
      detail: p.error ? '' : [...new Set(p.changes.filter((c) => c.kind !== 'unmanaged').map((c) => c.vm))].join(', ') || 'nothing to create or change',
    },
    guests: {
      tone: runs.length ? 'busy' : 'none',
      headline: runs.length ? plural(runs.length, 'machine') : 'nothing to run',
      detail: runs.length ? `${plural(nMods, 'module')}, check first, fix the rest` : 'no started machine has modules',
    },
    verify: {
      tone: v.checked == null ? 'none' : v.error ? 'bad' : v.ok ? 'ok' : 'drift',
      headline: v.checked == null ? 'never checked' : v.error ? 'check failed' : v.ok ? 'matches the spec' : plural(v.infra + v.guest, 'difference'),
      detail: v.checked == null ? 'run a drift check to compare' : v.error ? `${v.error.slice(0, 120)} (${ago(v.checked)})` : `last check ${ago(v.checked)}`,
    },
  }
}

/** The four stages as one line of connected boxes; the ones the chosen action runs are lit. */
export function StageFlow({ views, active, status, onPick }: {
  views: Partial<Record<RolloutStage, StageView>>; active: RolloutStage[]; status?: Partial<Record<RolloutStage, string>>
  onPick?: (s: RolloutStage) => void
}) {
  return (
    <ol className="ro-flow">
      {STAGES.map((st, i) => {
        const v = views[st.id]
        const on = active.includes(st.id) || st.id === 'spec'
        const run = status?.[st.id]
        return (
          <li key={st.id} className={`ro-node${on ? ' on' : ' dim'}${run ? ` run-${run}` : ''}`}>
            {i > 0 && <span className={`ro-link${active.includes(st.id) && (active.includes(STAGES[i - 1].id) || STAGES[i - 1].id === 'spec') ? ' on' : ''}`} aria-hidden><Icon name="right" /></span>}
            <button type="button" className="ro-box" onClick={() => onPick?.(st.id)}>
              <span className="ro-num">{st.n}</span>
              <span className="ro-body">
                <span className="ro-title"><Icon name={st.icon} /> {st.title}
                  {run ? <Badge tone={run === 'failed' ? 'bad' : run === 'succeeded' ? 'ok' : run === 'running' ? 'busy' : 'neutral'}>{run}</Badge>
                    : !on ? <span className="muted small">skipped</span> : null}
                </span>
                <span className="muted small">{st.sub}</span>
                {v && <span className="ro-head"><Led tone={v.tone} /> {v.headline}</span>}
                {v && v.detail && <span className="muted small">{v.detail}</span>}
              </span>
            </button>
          </li>
        )
      })}
    </ol>
  )
}

/** #/rollout and #/rollout/<vm>: what a deploy would do, stage by stage, and the button that does it. */
export default function RolloutPage({ vm }: { vm?: string }) {
  const [data, setData] = useState<Rollout | null>(null)
  // Three things kept apart: is a read under way, what was read last (and when), and why the last read failed.
  // `data` stays on screen after a failed refresh, but it is only a valid plan while `fresh` is true.
  const [loading, setLoading] = useState(false)
  const [loadedAt, setLoadedAt] = useState<number | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [fresh, setFresh] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // after a machine was removed from the spec the page opens for exactly that: Proxmox only, the choice in view
  const [afterRemoval] = useState(takeRemoval)
  const [pickedRoll, setRoll] = useState<JobAction>(afterRemoval ? 'apply' : 'deploy')
  const [pickedCheck, setCheck] = useState<JobAction>('check')
  // which of the two buttons the lit stages are about: the one whose part of the card was used last
  const [side, setSide] = useState<'roll' | 'check'>('roll')
  const [allowDestroy, setAllowDestroy] = useState(false)
  const [allowReplace, setAllowReplace] = useState(false)
  const [starting, setStarting] = useState<JobAction | null>(null)
  // Locks the start in the same tick: `starting` only reaches the button with the next render.
  const launching = useRef(false)
  const startError = useRef<HTMLDivElement>(null)
  const [flash] = useState(takeFlash)
  const { can, limited, role } = useRole()
  const canWrite = can(vm)
  const mayDelete = can(vm, 'delete')

  // What the start handler trusts: set and cleared in the same tick as the read, not one render later.
  const freshPlan = useRef(false)
  // How many machines the inventory has (VMs and physical hosts). The rollout of one machine does not say,
  // so the two lists are asked; null while either is not here, and the drift check then names no number.
  const [inventory, setInventory] = useState<string[] | null>(null)
  const machines = inventory && inventory.length
  const reads = useRef(0)
  const load = useCallback(() => {
    const read = ++reads.current
    // The approvals belong to the plan that was on screen: they go the moment it is read again,
    // not when (and if) the answer arrives.
    freshPlan.current = false
    setFresh(false); setAllowDestroy(false); setAllowReplace(false)
    setLoading(true); setLoadError(null); setError(null)
    setInventory(null)
    Promise.all([api.vms(), api.hosts()])
      .then(([v, h]) => { if (read === reads.current) setInventory([...v.map((x) => x.vm.name), ...h.hosts.map((x) => x.host.name)]) })
      .catch(() => { /* no number at the drift check and no other machine to pick */ })
    api.rollout(vm).then((d) => {
      if (read !== reads.current) return
      setData(d); setLoadedAt(Date.now() / 1000); setFresh(true); freshPlan.current = true
    }).catch((e) => { if (read === reads.current) setLoadError((e as Error).message) })
      .finally(() => { if (read === reads.current) setLoading(false) })
  }, [vm])
  useEffect(load, [load])
  // The message is below the button: on a small screen it may be just out of sight.
  useEffect(() => { if (error) startError.current?.scrollIntoView({ block: 'nearest' }) }, [error])

  // A physical host has no Proxmox part: only the modules and the drift check run for it.
  const physical = !!vm && data?.guests.vms.find((g) => g.vm === vm)?.kind === 'host'
  const rolls = physical ? ROLLS.filter((x) => x.action === 'configure') : ROLLS
  const roll = rolls.find((x) => x.action === pickedRoll) ?? rolls[0]
  // A drift check is about every machine: not for somebody who is limited to some.
  const checks = checksFor(vm, machines).filter((x) => !(limited && x.action === 'drift'))
  const check = checks.find((x) => x.action === pickedCheck) ?? checks[0]
  const shown = side === 'check' ? check.action : roll.action
  const views = useMemo(() => {
    if (!data) return {}
    const all = stageViews(data)
    return physical ? { ...all, proxmox: { tone: 'none' as const, headline: 'not used', detail: 'physical host, SSH only' } } : all
  }, [data, physical])
  const active = data?.actions[shown] ?? []
  const changes = data?.proxmox.changes ?? []
  // the approvals, the lock and the hints are about the rollout, whichever stages are lit
  const touchesPve = !!data?.actions[roll.action]?.includes('proxmox')
  const names = (kind: string) => [...new Set(changes.filter((c) => c.kind === kind).map((c) => (c.vmid ? `${c.vm} (#${c.vmid})` : c.vm)))]
  const destroys = touchesPve ? names('destroy') : []
  const replaces = touchesPve ? names('replace') : []
  const hasDestroy = destroys.length > 0
  const hasReplace = replaces.length > 0
  const planErrors = touchesPve ? names('error') : []
  // a run that touches Proxmox cannot succeed while Proxmox is unreachable or the plan has errors
  const blocked = !touchesPve ? null
    : !fresh ? (loading ? 'The plan is being read again. A rollout to Proxmox is locked until it is here.'
      : 'This plan could not be read again and may be out of date. A rollout to Proxmox is locked until a retry succeeds.')
    : data?.proxmox.error ? `Proxmox is not reachable: ${data.proxmox.error}`
      : planErrors.length ? `The plan has ${planErrors.length === 1 ? 'an error' : 'errors'} for ${planErrors.join(', ')}. Fix ${planErrors.length === 1 ? 'it' : 'them'} first (see stage 2 below), or take “Software only” under More options.`
        : null
  const label = rollLabel(vm, roll === rolls[0] ? null : roll.title)
  const hints = skipHints(roll.action, destroys, replaces, { destroy: allowDestroy, replace: allowReplace })

  // what is typed before machines are destroyed: the name of the one, or how many they are
  const typedFor = (names: string[]) => (names.length === 1 ? names[0].replace(/ \(#\d+\)$/, '') : `${names.length} machines`)
  const rollOut = async () => {
    // Never change Proxmox from a plan that is being read again or whose refresh failed.
    if (launching.current || (touchesPve && !freshPlan.current)) return
    setSide('roll')
    const options: Record<string, unknown> = {}
    if (touchesPve && allowReplace && hasReplace) {
      // the tick alone is easy to set in passing: say once more what is lost, machine by machine
      const lines = replaceLines(changes)
      if (!await ask(`Destroy and rebuild ${replaces.length === 1 ? 'this machine' : `these ${replaces.length} machines`}?\n\n${lines.join('\n')}\n\nThe machine is deleted with its disks and created again from the image. All data on its disks is lost. This cannot be undone.`, { action: 'Destroy and rebuild', danger: true, typed: typedFor(replaces) })) return
    }
    if (touchesPve && allowDestroy && hasDestroy) {
      // the same second question as for a replace: what goes, disk by disk, and the newest backup
      if (!await ask(`Destroy ${destroys.length === 1 ? 'this machine' : `these ${destroys.length} machines`}?\n\n${destroyLines(changes).join('\n')}\n\n${destroys.length === 1 ? 'It is' : 'They are'} no longer in the spec. The machine is deleted with its disks. This cannot be undone.`, { action: 'Destroy', danger: true, typed: typedFor(destroys) })) return
    }
    // the questions took time: the plan may be read again by now, or a start may be on its way
    if (launching.current || (touchesPve && !freshPlan.current)) return
    if (touchesPve) {
      Object.assign(options, { allow_destroy: allowDestroy, allow_replace: allowReplace,
        destroy_vmids: changes.filter((c) => c.kind === 'destroy' && c.vmid).map((c) => c.vmid) })
      // exactly the replacements on screen: the run plans again and stops when its plan replaces anything else
      if (allowReplace && hasReplace) options.replace_vms = replaceConfirms(changes)
      // and the disks on screen of what is destroyed: a machine with another disk by then is kept
      if (allowDestroy && hasDestroy) options.destroy_vms = destroyConfirms(changes)
    }
    await launch(roll.action, vm ?? null, options)
  }
  const launch = async (action: JobAction, target: string | null, options: Record<string, unknown>) => {
    if (launching.current) return
    setError(null)
    // every question is answered: from here to the answer of the API there is one start, and the button says so
    launching.current = true
    setStarting(action)
    try {
      const job = await api.startJob(action, target, options)
      go(`/jobs/${job.id}`)  // the button stays locked until the run's page replaces this one
    } catch (e) { setError((e as Error).message); launching.current = false; setStarting(null) }
  }
  const compare = () => {
    setSide('check')  // not every browser gives a clicked button the focus
    return check.action === 'drift' ? launch('drift', null, { guests: true }) : launch(check.action, vm ?? null, {})
  }
  const scroll = (s: RolloutStage) => document.getElementById(`ro-${s}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })

  return (
    <>
      <header className="page-head">
        <div>
          {vm && <div className="muted small"><a href="#/machines">Machines</a> / <a href={machineHref(vm, physical ? 'host' : 'vm')}>{vm}</a> / rollout</div>}
          <h1>Rollout{vm ? `: ${vm}` : ''}</h1>
          <p className="muted">Brings what is saved onto Proxmox and into the machines. <DocsLink to="rollout" /></p>
        </div>
        <div className="row gap wrap">
          <RolloutViews at="rollout" vm={vm} />
          <select className="ro-pick" aria-label="Rollout of" value={vm ?? ''} onChange={(e) => go(e.target.value ? `/rollout/${encodeURIComponent(e.target.value)}` : '/rollout')}>
            <option value="">All machines</option>
            {[...new Set([...(vm ? [vm] : []), ...(inventory ?? [])])].sort().map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
          <button onClick={load} disabled={loading}><Icon name="loop" /> {loading ? 'Reading…' : 'Refresh'}</button>
        </div>
      </header>
      {!vm && <DeletionsWait />}
      {data && !fresh && (
        <p className="warn" role="status">
          <Icon name="alert" size={14} />
          <span>
            {loading ? 'Reading the spec and Proxmox again… ' : <>Could not read the rollout again: {loadError}. </>}
            Showing the last state, read {ago(loadedAt)} ({when(loadedAt)}).
          </span>
          {!loading && <button type="button" className="small" onClick={load}><Icon name="loop" /> Retry</button>}
        </p>
      )}
      {!data && loadError && (
        <div className="row">
          <ErrorBox error={loadError} />
          <button type="button" onClick={load}><Icon name="loop" /> Retry</button>
        </div>
      )}
      {flash && <p className="warn" role="status"><Icon name="alert" size={14} /> <span>{flash}</span></p>}
      {!data && !loadError && <p className="muted">Reading the spec and Proxmox…</p>}
      {data && (
        <div className="stack">
          {!vm && <RolloutParts changes={changes} />}
          <Card className="ro-card" title={vm ? undefined : 'Everything at once, stage by stage'}>
            <StageFlow views={views} active={active} onPick={scroll} />
            <div className="ro-go" onFocus={() => setSide('roll')}>
              <div className="stack-tight">
                {mayDelete && hasDestroy && <label className="check"><input type="checkbox" checked={allowDestroy} disabled={!fresh} onChange={(e) => setAllowDestroy(e.target.checked)} /> <span>Allow destroying <strong className="mono">{destroys.join(', ')}</strong>: no longer in the spec, the machine and its disks are deleted</span></label>}
                {mayDelete && hasReplace && <label className="check"><input type="checkbox" checked={allowReplace} disabled={!fresh} onChange={(e) => setAllowReplace(e.target.checked)} /> <span>Allow replacing <strong className="mono">{replaces.join(', ')}</strong>: the image, storage or node changed, so the machine is destroyed and built again. All data on its disks is lost</span></label>}
                {blocked && <span className="ro-why" role="alert">{blocked}</span>}
                {!blocked && hints.map((h) => <span key={h} className="muted small ro-hint">{h}</span>)}
                {!blocked && hints.length === 0 && <span className="muted small">{roll.text}</span>}
              </div>
              {canWrite
                ? <StartButton primary={!!vm} label={label} starting={starting === roll.action} disabled={!!blocked || !!starting} why={blocked} onClick={rollOut} />
                : <ReadOnlyNote role={role} what={limited && !vm ? 'open the rollout of one of your machines to run it' : 'you can read the plan but not run it'} />}
            </div>
            {rolls.length > 1 && (
              <details className="advanced ro-more" open={afterRemoval || undefined} onFocus={() => setSide('roll')}>
                <summary>More options</summary>
                <Choice label="What to roll out" name="ro-roll" options={rolls} disabled={!!starting} value={roll.action} onPick={(x) => { setRoll(x); setSide('roll') }} />
              </details>
            )}
            {canWrite && (
              <div className="ro-go ro-check" onFocus={() => setSide('check')}>
                {checks.length > 1
                  ? <Choice label="What to compare" name="ro-check" options={checks} disabled={!!starting} value={check.action} onPick={(x) => { setCheck(x); setSide('check') }} />
                  : <span><strong>{check.title}</strong> <code className="muted small">{check.action}</code><span className="muted small ro-opt-text">{check.text}</span></span>}
                <StartButton label="Check without changing" icon="eye" starting={starting === check.action} disabled={!!starting} onClick={compare} />
              </div>
            )}
            <span className="sr-only" role="status">{starting ? 'Starting the run…' : ''}</span>
            {error && <div ref={startError} className="ro-error"><ErrorBox error={error} /></div>}
          </Card>

          {!limited && <SpecStage r={data} on />}
          {!physical && <ProxmoxStage r={data} on={active.includes('proxmox')} />}
          <GuestStage r={data} on={active.includes('guests')} check={shown === 'check'} />
          <VerifyStage r={data} on={active.includes('verify')} />
        </div>
      )}
    </>
  )
}

/** One of several, each with a sentence. The name of the action is there for those who know it from the CLI or a job. */
function Choice({ label, name, options, value, disabled, onPick }: {
  label: string; name: string; options: { action: JobAction; title: string; text: string }[]; value: JobAction; disabled: boolean; onPick: (a: JobAction) => void
}) {
  return (
    <div className="ro-opts" role="radiogroup" aria-label={label}>
      {options.map((x) => (
        <label key={x.action} className="check ro-opt">
          <input type="radio" name={name} checked={value === x.action} disabled={disabled} onChange={() => onPick(x.action)} />
          <span><strong>{x.title}</strong> <code className="muted small">{x.action}</code><span className="muted small ro-opt-text">{x.text}</span></span>
        </label>
      ))}
    </div>
  )
}

/** aria-disabled while starting, not disabled: a disabled button drops the keyboard focus. */
function StartButton({ label, icon = 'play', starting, disabled, primary, why, onClick }: {
  label: string; icon?: string; starting: boolean; disabled: boolean; primary?: boolean; why?: string | null; onClick: () => void
}) {
  return (
    <button className={[primary && 'primary', starting && 'starting'].filter(Boolean).join(' ') || undefined} disabled={!starting && disabled} aria-disabled={starting || undefined} title={why ?? undefined} onClick={onClick}>
      <span className="swap-label" data-other={starting ? label : STARTING}><span><Icon name={icon} /> {starting ? STARTING : label}</span></span>
    </button>
  )
}

function StageCard({ id, n, title, on, actions, children }: { id: RolloutStage; n: number; title: string; on: boolean; actions?: ReactNode; children: ReactNode }) {
  return (
    <Card id={`ro-${id}`} className={`ro-stage${on ? '' : ' dim'}`} title={<><span className="ro-num small">{n}</span> {title}{!on && <span className="muted small"> · not part of this run</span>}</>} actions={actions}>
      {children}
    </Card>
  )
}

const COMMITS_SHOWN = 3
const Commits = ({ list }: { list: Rollout['spec']['since_last_rollout'] }) => (
  <ul className="ro-commits">
    {list.map((c) => <li key={c.hash}><code>{c.hash}</code> <span>{commitText(c.subject)}</span> <span className="muted small">{c.author} · {stamp(new Date(c.date))}</span></li>)}
  </ul>
)

function SpecStage({ r, on }: { r: Rollout; on: boolean }) {
  const s = r.spec
  // one alone behind a click would save nothing
  const cut = s.since_last_rollout.length > COMMITS_SHOWN + 1 ? COMMITS_SHOWN : s.since_last_rollout.length
  const few = s.since_last_rollout.slice(0, cut), more = s.since_last_rollout.slice(cut)
  return (
    <StageCard id="spec" n={1} title="Spec: what you changed" on={on} actions={<a href="#/history" className="small">full history</a>}>
      <p className="muted small">
        {s.last_rollout
          ? <>Last rollout: <a href={`#/jobs/${s.last_rollout.id}`}>{runWord(s.last_rollout.action)}</a> {ago(s.last_rollout.finished)} ({when(s.last_rollout.finished)}).</>
          : <>No successful rollout is among the runs that are kept, so these are the last commits.</>}
      </p>
      {Object.entries(s.broken).map(([f, e]) => <div key={f} className="error small"><code>{f}</code>: {e}</div>)}
      {s.since_last_rollout.length === 0 ? <p className="muted">No new commits since the last rollout.</p> : (
        <>
          <Commits list={few} />
          {more.length > 0 && <details className="ro-fold"><summary>{plural(more.length, 'more commit')}</summary><Commits list={more} /></details>}
        </>
      )}
    </StageCard>
  )
}

function ProxmoxStage({ r, on }: { r: Rollout; on: boolean }) {
  const p = r.proxmox
  const groups = useMemo(() => {
    const out = new Map<string, Change[]>()
    for (const c of p.changes) out.set(c.vm, [...(out.get(c.vm) ?? []), c])
    return [...out.entries()]
  }, [p.changes])
  return (
    <StageCard id="proxmox" n={2} title="Proxmox: infrastructure" on={on}>
      <p className="muted small">Read from Proxmox{p.checked ? ` ${when(p.checked)}` : ' just now'}. Only machines with Proxer's tag are touched.</p>
      {p.error && <div className="error small">{p.error}</div>}
      {!p.error && groups.length === 0 && <p className="muted">Everything on Proxmox already matches the spec.</p>}
      <FitWarnings warnings={p.warnings} named />
      <div className="ro-vms">
        {groups.map(([name, cs]) => {
          const main = cs.find((c) => ['create', 'destroy', 'replace', 'error', 'unmanaged'].includes(c.kind))
          const k = kindOf(main?.kind ?? 'update')
          return (
            <div key={name} className={`ro-vm k-${main?.kind ?? 'update'}`}>
              <div className="ro-vm-head">
                <span className={`ro-sym t-${k.tone}`} aria-hidden>{k.sym}</span>
                <strong className="mono">{name}</strong>
                {cs[0].vmid ? <span className="muted small">#{cs[0].vmid}</span> : null}
                <Badge tone={k.tone}>{main ? k.word : plural(cs.length, 'change')}</Badge>
              </div>
              <ul className="ro-fields">
                {cs.filter((c) => c !== main || c.field || c.note || c.loses?.length || c.backup).map((c, i) => {
                  const kk = kindOf(c.kind)
                  return (
                    <li key={i}>
                      <span className={`ro-sym small t-${kk.tone}`}>{kk.sym}</span>
                      <div className="ro-what">
                      {c.field ? <><FieldName field={c.spec_field ?? c.field} /> <FieldDiff field={c.spec_field ?? c.field} from={c.current} to={c.desired} /></>
                        : <span>{kk.word}</span>}
                      {c.note && <span className="muted small"> {c.note}</span>}
                      {(c.kind === 'replace' || c.kind === 'destroy') && !!c.loses?.length && <span className="muted small"> Deleted with it: <span className="mono">{c.loses.join(', ')}</span></span>}
                      {(c.kind === 'replace' || c.kind === 'destroy') && c.loses == null && <span className="small ro-backup-warn"> {NOT_READ[0].toUpperCase() + NOT_READ.slice(1)}.</span>}
                      {(c.kind === 'replace' || c.kind === 'destroy') && c.backup && <span className={`small ${c.backup.state === 'current' ? 'muted' : 'ro-backup-warn'}`}> Last backup: {c.backup.text}</span>}
                      </div>
                    </li>
                  )
                })}
              </ul>
            </div>
          )
        })}
      </div>
    </StageCard>
  )
}

const FEW_GUESTS = 6

/** One machine of the third stage, with the modules a run goes through. */
function GuestBox({ v }: { v: RolloutGuest }) {
  return (
    <div className={`ro-guest${v.runs ? '' : ' dim'}`}>
      <div className="ro-vm-head">
        <Led tone={!v.runs ? 'none' : v.drift ? 'drift' : v.new ? 'busy' : 'ok'} />
        <a className="mono" href={machineHref(v.vm, v.kind)}><strong>{v.vm}</strong></a>
        {v.kind === 'host' && <Badge>host</Badge>}{v.kind === 'container' && <Badge>container</Badge>}
        {v.new && <Badge tone="busy">new</Badge>}
        {v.drift > 0 && <Badge tone="drift">{v.drift} drift</Badge>}
        {!v.runs && <span className="muted small">skipped: {v.reason}</span>}
        {v.runs && v.reason && <span className="muted small">{v.reason}</span>}
      </div>
      {v.modules.length > 0 && (
        <details className="ro-fold" open={v.modules.some((mod) => mod.error) || undefined}>
        <summary>{plural(v.modules.length, 'module')}</summary>
        <ol className="ro-mods">
          {v.modules.map((mod) => (
            <li key={mod.id} className={mod.error ? 'bad' : ''} title={mod.error ?? plural(mod.steps, 'step')}>
              <a href={`#/modules/${encodeURIComponent(baseId(mod.id))}`}>{moduleLabel(mod.id, mod.name)}</a>
              <span className="muted small">{mod.steps} steps{mod.source === 'baseline' ? ' · baseline' : ''}</span>
            </li>
          ))}
        </ol>
        </details>
      )}
      {v.warnings.map((w) => <div key={w} className="warn small">{w}</div>)}
    </div>
  )
}

function GuestStage({ r, on, check }: { r: Rollout; on: boolean; check: boolean }) {
  const g = r.guests
  // in sight is what is special about a machine; a few machines are all in sight
  const special = (v: RolloutGuest) => v.new || v.drift > 0 || !v.runs || !!v.reason || v.warnings.length > 0 || v.modules.some((m) => m.error)
  const folds = g.vms.length > FEW_GUESTS
  const shown = folds ? g.vms.filter(special) : g.vms, calm = folds ? g.vms.filter((v) => !special(v)) : []
  return (
    <StageCard id="guests" n={3} title="Guests: software" on={on}>
      <p className="muted small">
        A run {check ? 'only reports' : 'changes only'} what differs.
        {g.last_configure && <> Last run: <a href={`#/jobs/${g.last_configure.id}`}>{runWord(g.last_configure.action)}</a> {ago(g.last_configure.finished)}.</>}
      </p>
      {g.vms.length === 0 && <p className="muted">No machines in the spec.</p>}
      {shown.length > 0 && <div className="ro-guests">{shown.map((v) => <GuestBox key={v.vm} v={v} />)}</div>}
      {calm.length > 0 && (
        <details className="ro-fold"><summary>{plural(calm.length, `${shown.length ? 'more ' : ''}machine`)}, no drift known</summary>
          <div className="ro-guests">{calm.map((v) => <GuestBox key={v.vm} v={v} />)}</div></details>
      )}
    </StageCard>
  )
}

function VerifyStage({ r, on }: { r: Rollout; on: boolean }) {
  const v = r.verify
  return (
    <StageCard id="verify" n={4} title="Verify: does reality match the spec?" on={on} actions={<a href="#/rollout/~drift" className="small">see the drift</a>}>
      <p className="muted small">A drift check changes nothing. You decide about each difference under Drift.</p>
      {v.checked == null ? <p className="muted">Never checked yet.</p> : (
        <p><Led tone={v.error ? 'bad' : v.ok ? 'ok' : 'drift'} /> {v.error ? v.error : v.ok ? 'Everything matched the spec' : `${v.infra} on Proxmox and ${v.guest} on the guests differ`} <span className="muted small">({when(v.checked)})</span></p>
      )}
    </StageCard>
  )
}

const RUN_STAGES: Record<string, RolloutStage[]> = {
  plan: ['proxmox'], apply: ['proxmox'], deploy: ['proxmox', 'guests'], configure: ['guests'], check: ['guests'], drift: ['verify'],
}

/** The stage line of an ad-hoc plan/apply/deploy/configure/check/drift run, lit as the run goes. */
export function RunStages({ job, status, events }: { job: Job; status: string; events: JobEvent[] }) {
  const active = RUN_STAGES[job.action]
  if (!active) return null
  const running = status === 'running' || status === 'queued'
  const pveEv = events.filter((e) => e.type === 'change' || e.type === 'vm')
  const guestEv = events.filter((e) => e.type === 'task' || e.type === 'host')
  const pveFailed = pveEv.some((e) => e.status === 'failed')
  const reachedGuests = guestEv.length > 0 || (!active.includes('proxmox') && status !== 'queued')
  const st: Partial<Record<RolloutStage, string>> = {}
  const views: Partial<Record<RolloutStage, StageView>> = { spec: { tone: 'none', headline: 'read when the run started', detail: '' } }
  if (active.includes('proxmox')) {
    const plan = [...events].reverse().find((e) => e.type === 'plan') as (JobEvent & { changes: Change[] }) | undefined
    const applied = pveEv.filter((e) => e.status === 'applied').length
    st.proxmox = pveFailed ? 'failed' : job.action === 'plan' ? (running ? 'running' : status)
      : reachedGuests || !running ? (status === 'failed' && !reachedGuests ? 'failed' : status === 'cancelled' && !reachedGuests ? 'cancelled' : 'succeeded') : status
    views.proxmox = {
      tone: pveFailed ? 'bad' : st.proxmox === 'running' ? 'busy' : 'ok',
      headline: job.action === 'plan' ? `${plural(plan?.changes.length ?? 0, 'change')} planned` : `${plural(applied, 'change')} applied`,
      detail: plan ? `${plan.changes.length} in the plan` : '',
    }
  }
  if (active.includes('guests')) {
    const tasks = events.filter((e) => e.type === 'task')
    const n = (s: string) => tasks.filter((e) => e.status === s).length
    const bad = n('failed') + events.filter((e) => e.type === 'host' && e.status === 'unreachable').length
    st.guests = !reachedGuests ? (running ? 'pending' : status === 'succeeded' ? 'succeeded' : 'skipped')
      : running ? 'running' : bad ? 'failed' : status
    views.guests = {
      tone: bad || st.guests === 'failed' ? 'bad' : st.guests === 'running' ? 'busy' : st.guests === 'succeeded' ? 'ok' : 'none',
      headline: reachedGuests ? `${n('changed')} changed · ${n('ok')} ok` : 'waiting for Proxmox',
      detail: bad ? `${bad} failed` : n('drift') ? `${n('drift')} would change` : '',
    }
  }
  if (active.includes('verify')) {
    st.verify = status
    const d = [...events].reverse().find((e) => e.type === 'drift') as (JobEvent & { items: unknown[] }) | undefined
    views.verify = { tone: !d ? 'none' : d.items.length ? 'drift' : 'ok', headline: d ? (d.items.length ? plural(d.items.length, 'difference') : 'matches the spec') : 'checking…', detail: '' }
  }
  return (
    <Card title="Stages" actions={<a className="small" href={job.target ? `#/rollout/${encodeURIComponent(job.target)}` : '#/rollout'}>rollout page</a>}>
      <StageFlow views={views} active={active} status={st} />
    </Card>
  )
}
