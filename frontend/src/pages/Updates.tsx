import { Fragment, useCallback, useEffect, useState, type ReactNode } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import GoodToKnow from '../components/GoodToKnow'
import { Badge, Card, ErrorBox, Led, Field, Modal } from '../components/ui'
import { RebootAllDialog, RebootDialog } from '../components/RebootDialog'
import RowMenu from '../components/RowMenu'
import { followJob } from '../followJob'
import { useRole } from '../me'
import { machineHref } from '../machines'
import { go } from '../router'
import { useRunEnded } from '../runs'
import { Icon } from '../components/icons'
import { ImageVersionDialog } from '../components/ImageVersions'
import { HubStateBadge } from '../components/HubBits'
import { plural, when as hubWhen } from '../hub'
import type { CheckRow, ContainerStatus, HubUpdates, MachineRef, NasUpdate, UpdateContainer, UpdateReport, VulnReport } from '../types'
import { HubModuleDialog } from './Hub'
import { ImageUpdateDialog } from './Images'
import Vulnerabilities from './Vulns'
import { stampOf } from '../time'
import { installable, pending, updateRows, type UpdateFilter, type UpdateRow } from '../updateList'

const when = (t?: number | null) => stampOf(t)
const STATUS_LABEL: Record<ContainerStatus, string> = {
  current: 'up to date', outdated: 'update available', recreate: 'newer image pulled', pinned: 'pinned',
  local: 'local build', unknown: 'unknown',
}
/** What finds or installs updates; a job may do either. */
const UPDATE_RUNS = ['updates', 'upgrade', 'pipeline'] as const
const EVERY_HOURS = 6  // what "Switch it on" sets, the same as on a new installation
const readRow = (checks?: CheckRow[]) => checks?.find((c) => c.id === 'updates') ?? null

/** Small badges for a machine card: "12 updates", "3 security", "reboot". Empty when nothing is pending. */
export function UpdateBadges({ report }: { report?: UpdateReport }) {
  const s = report?.summary
  if (!s || report?.error) return null
  const n = pending(report)
  if (n === 0 && !s.reboot) return null
  return (
    <div className="upd-card-row">
      {n > 0 && <a href="#/updates" className={`badge upd-badge ${s.security ? 'upd-security' : ''}`}
        title={`${plural(s.packages, 'package')}${s.security ? `, ${s.security} security` : ''}, ${plural(s.images_outdated + (s.images_newer ?? 0), 'container image')}`}>
        ↑ {n} update{n === 1 ? '' : 's'}</a>}
      {s.reboot && <a href="#/updates" className="badge upd-reboot" title="The guest asks for a reboot">reboot</a>}
    </div>
  )
}

function ContainerBadge({ c }: { c: UpdateContainer }) {
  const cls = c.status === 'outdated' || c.status === 'recreate' ? 'upd-avail' : c.status === 'current' ? 'ok' : ''
  return <span className={`badge ${cls}`} title={c.note || undefined}>{STATUS_LABEL[c.status] ?? c.status}</span>
}

export default function Updates() {
  const [vms, setVms] = useState<MachineRef[]>([])
  const [reports, setReports] = useState(() => seen<{ vms: Record<string, UpdateReport> }>('/api/updates')?.vms ?? {})
  const [vulns, setVulns] = useState(() => seen<{ vms: Record<string, VulnReport> }>('/api/vulns')?.vms ?? {})
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [error, setError] = useState<string | null>(null)
  const [checking, setChecking] = useState<{ job: string; target: string | null } | null>(null)
  const [lost, setLost] = useState(false)
  const [dialog, setDialog] = useState<string | null>(null)
  const [staged, setStaged] = useState(false)
  const [reboot, setReboot] = useState<string | null>(null)
  const [rebootAll, setRebootAll] = useState(false)
  const [filter, setFilter] = useState<UpdateFilter | null>(null)
  const [turning, setTurning] = useState(false)
  const { admin, canWrite, can, canOn, limited } = useRole()
  // whether anything looks for updates by itself: the page Checks knows (closed to an account with machine groups)
  const [auto, setAuto] = useState(() => readRow(seen<{ checks: CheckRow[] }>('/api/checks')?.checks))
  const loadAuto = useCallback(() => (limited ? Promise.resolve() : api.checks().then((r) => setAuto(readRow(r.checks))).catch(() => {})), [limited])
  useEffect(() => { void loadAuto() }, [loadAuto])

  const read = useCallback(() => Promise.all([api.machines(), api.updates(), api.vulns()])
    .then(([v, u, x]) => { setVms(v); setReports(u.vms); setVulns(x.vms) }), [])
  const load = () => read().catch((e) => setError(e.message))
  useEffect(() => { read().catch((e) => setError(e.message)) }, [read])
  // A check in the background has ended: only the numbers change. When this fails, the next one brings them.
  const refresh = useCallback(() => { read().catch(() => {}); void loadAuto() }, [read, loadAuto])
  useRunEnded(UPDATE_RUNS, refresh)
  // An account with machine groups does not see the runs over all machines
  useEffect(() => {
    if (!limited) return
    const t = window.setInterval(() => { if (!document.hidden) refresh() }, 60000)
    return () => window.clearInterval(t)
  }, [limited, refresh])

  // Follows the update check until it ends. A failed question keeps the run and its link (see followJob).
  useEffect(() => {
    if (!checking) return
    const { job } = checking
    return followJob(job, {
      onLost: setLost,
      onEnd: (j) => {
        setChecking(null); setLost(false); load()
        if (j.status !== 'succeeded') setError(`The update check ${j.status === 'cancelled' ? 'was cancelled' : 'failed'}. [run ${j.id}]`)
      },
      onGone: () => { setChecking(null); setLost(false); load(); setError(`The update check is no longer in the list of runs, its result is unknown. [run ${job}]`) },
    })
  }, [checking])

  const check = async (target: string | null) => {
    setError(null)
    try { const j = await api.startJob('updates', target); setChecking({ job: j.id, target }) } catch (e) { setError((e as Error).message) }
  }

  const switchOn = async () => {
    setError(null); setTurning(true)
    try {
      const now = await api.settings()  // on top of what is stored: another page may have saved meanwhile
      if (!now.updates_interval_hours) await api.saveSettings({ ...now, updates_interval_hours: EVERY_HOURS })
      await loadAuto()
      await check(null)
    } catch (e) { setError((e as Error).message) } finally { setTurning(false) }
  }

  const rows = updateRows(vms, reports, vulns)
  const row = (name: string | null) => rows.find((x) => x.m.name === name)
  const of = (g: UpdateRow['group']) => rows.filter((x) => x.group === g)
  const checked = rows.filter((x) => x.r?.summary && !x.r.error && !x.r.skipped)
  // A pilot has to be a machine the last check reached; the run then takes every other running machine.
  const pilots = vms.filter((v) => checked.some((x) => x.m.name === v.name)).map((v) => v.name)
  const reachable = vms.filter((v) => !reports[v.name]?.skipped).map((v) => v.name)
  const sum = (k: UpdateFilter) => rows.reduce((n, x) => n + x.counts[k], 0)
  const facts = ([
    ['failed', 'bad', 'check', 'failed', 'whose check failed'],
    ['packages', 'warn', 'package', 'pending', 'with pending packages'],
    ['security', 'bad', 'security update', '', 'with security updates'],
    ['reboot', 'warn', 'reboot', 'needed', 'that need a reboot'],
    ['images', 'warn', 'container image', 'outdated', 'with outdated container images'],
    ['versions', 'warn', 'newer image version', '', 'with a newer image version'],
    // a check that could not read everything does not say that nothing is pending
    ['partly', 'warn', '', 'checked only in part', 'where something could not be read, such as the package list or the registry of an image'],
  ] as const).map(([key, tone, what, word, which]) => ({ key, tone, which, n: sum(key), text: [what && plural(sum(key), what).replace(/^\d+ /, ''), word].filter(Boolean).join(' ') }))
    .filter((f) => f.n > 0 || f.key === filter)
  const fine = of('fine'), unchecked = of('unchecked')
  const shown = filter ? rows.filter((x) => x.counts[filter] > 0) : of('open')
  const due = rows.filter((x) => x.reboot)
  const inTurn = due.filter((x) => x.m.kind !== 'host')  // a physical host takes everything on it along: only on its own
  const rebooter = (name: string) => (row(name)?.reboot && can(name) ? () => setReboot(name) : undefined)
  const table = (list: UpdateRow[]) => <MachineTable rows={list} open={open} busy={!!checking} onToggle={(n) => setOpen((o) => ({ ...o, [n]: !o[n] }))}
    onCheck={check} onUpdate={setDialog} rebooter={rebooter} />

  return (
    <>
      <header className="page-head">
        <div>
          <div className="title-row">
            <h1>Updates</h1>
            {vms.length > 0 && <span className="page-facts" role="group" aria-label="Filter the machines">
              <span className="fact"><strong>{checked.length} of {vms.length}</strong> machines checked</span>
              {facts.map((f) => <button key={f.key} type="button" className={`fact fact-switch${filter === f.key ? ' active' : ''}`} aria-pressed={filter === f.key}
                title={filter === f.key ? 'Show all machines again' : `Show only the machines ${f.which}`} onClick={() => setFilter(filter === f.key ? null : f.key)}>
                <Led tone={f.tone} /><strong>{f.n}</strong> {f.text}</button>)}
              {checked.length > 0 && !facts.length && <span className="fact"><Led tone="ok" />nothing pending</span>}
            </span>}
          </div>
          <p className="muted">Nothing is installed until you update. <DocsLink to="updates" /></p>
          {auto?.on === false && <p className="muted small">Nothing looks for updates by itself. {admin
            ? <button className="small" disabled={turning || !!checking} title="Looks for updates now and then every 6 hours. It installs nothing." onClick={switchOn}>Check every {EVERY_HOURS} hours</button>
            : <>Switch it on under <a href="#/checks">Checks</a>.</>}</p>}
          {auto?.on && <p className="muted small">{auto.setting?.value ? `Checked every ${auto.setting.value === 1 ? 'hour' : plural(auto.setting.value, 'hour')}` : 'Checked by a job'}{auto.next && `, next ${when(auto.next)}`}. <a href="#/checks">Change</a></p>}
        </div>
        <div className="row gap center wrap">
          {checking && <span className="muted small">Checking{checking.target ? ` ${checking.target}` : ''}… <a href={`#/jobs/${checking.job}`}>log</a>
            {lost && <> <Badge tone="bad" title="The run goes on in Proxer. This page asks again with a growing pause and reloads the results when the run has ended.">connection lost, retrying…</Badge></>}</span>}
          {inTurn.length > 1 && canOn(inTurn.map((x) => x.m.name)) && <button disabled={!!checking} title="Reboot the machines that need it, one after the other" onClick={() => setRebootAll(true)}>Reboot all…</button>}
          {canWrite && checked.some((x) => installable(x.r) || x.counts.partly) && <button disabled={!!checking} title="Update one machine first, check that its services are up again, and only then the others" onClick={() => setStaged(true)}>Update all…</button>}
          {canWrite && <button className="primary" disabled={!!checking} title="Read pending updates from every running machine (changes nothing on them)" onClick={() => check(null)}>Check all for updates</button>}
        </div>
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['updates', 'image_updates']} warn after={reports} />
      <Card className="stack-gap" title={filter ? 'Machines' : shown.length ? 'To do' : undefined} actions={filter && <>
        <span className="muted small" role="status">{shown.length} of {plural(vms.length, 'machine')}, filtered</span>
        <button className="small" onClick={() => setFilter(null)}><Icon name="x" />Show all</button></>}>
        {vms.length === 0 ? <p className="muted">No machines yet.</p>
          : shown.length ? table(shown)
            : filter ? <p className="muted">No machine any more.</p>
              : checked.length ? <p><Led tone="ok" /> Nothing is pending on {checked.length === vms.length ? 'any machine' : plural(checked.length, 'checked machine')}.</p>
                : <p className="muted">No machine has been checked yet.</p>}
      </Card>
      {!filter && fine.length > 0 && <Fold title="Up to date" note={plural(fine.length, 'machine')}>{table(fine)}</Fold>}
      {!filter && unchecked.length > 0 && <Fold title="Not checked" note={plural(unchecked.length, 'machine')}>{table(unchecked)}</Fold>}
      {!limited && <HubUpdatesCard />}
      {!limited && <NasUpdatesCard />}
      <div className="stack vul-wrap"><Vulnerabilities reports={vulns} busy={!!checking} onStarted={load} rebooter={rebooter} /></div>
      {staged && <StagedDialog pilots={pilots} machines={reachable} reports={reports} hosts={vms.some((v) => v.kind === 'host' && reachable.includes(v.name))} onClose={() => setStaged(false)} />}
      {dialog && reports[dialog] && <UpgradeDialog r={reports[dialog]} onClose={() => setDialog(null)} />}
      {reboot && row(reboot) && <RebootDialog machine={row(reboot)!.m} reason={row(reboot)!.reboot} onClose={() => setReboot(null)} />}
      {rebootAll && <RebootAllDialog rows={inTurn} hosts={due.filter((x) => x.m.kind === 'host').map((x) => x.m.name)} onClose={() => setRebootAll(false)} />}
    </>
  )
}

/** A card that starts closed: nothing in it waits for anybody. */
function Fold({ id, title, note, children }: { id?: string; title: string; note: ReactNode; children: ReactNode }) {
  return <section id={id} className="card stack-gap"><details className="card-fold"><summary><h2>{title}</h2><span className="muted small">{note}</span></summary>{children}</details></section>
}

function MachineTable({ rows, open, busy, onToggle, onCheck, onUpdate, rebooter }: {
  rows: UpdateRow[]; open: Record<string, boolean>; busy: boolean
  onToggle: (name: string) => void; onCheck: (name: string) => void; onUpdate: (name: string) => void; rebooter: (name: string) => (() => void) | undefined
}) {
  const { can } = useRole()
  const docker = rows.some((x) => x.r?.docker), reboots = rows.some((x) => x.reboot)
  const middle = 1 + Number(docker) + Number(reboots)
  return (
    <table className="table fold upd-table upd-machines">
      <thead><tr><th><span className="sr-only">Select or open</span></th><th>Machine</th><th>Packages</th>{docker && <th>Containers</th>}{reboots && <th>Reboot</th>}<th>Checked</th>
        <th><span className="sr-only">Actions</span></th><th><span className="sr-only">More actions</span></th></tr></thead>
      <tbody>
        {rows.map(({ m, r, reboot }) => {
          const s = r?.summary
          const isOpen = !!open[m.name] && !!s
          const onReboot = rebooter(m.name)
          const ready = !!s && !r?.error && !r?.skipped
          return (
            <Fragment key={m.name}>
              <tr className={s ? 'upd-row' : ''} onClick={() => s && onToggle(m.name)}>
                <td className="upd-caret muted">{s && <button className="icon-btn" aria-expanded={isOpen} aria-label={`${isOpen ? 'Hide' : 'Show'} details for ${m.name}`}
                  onClick={(e) => { e.stopPropagation(); onToggle(m.name) }}><Icon name={isOpen ? 'down' : 'right'} size={14} /></button>}</td>
                <td className="upd-name"><a className="token" href={machineHref(m.name, m.kind)} onClick={(e) => e.stopPropagation()}><strong>{m.name}</strong></a>{m.kind === 'host' && <> <Badge>host</Badge></>}{r?.os && <div className="muted small">{r.os}</div>}</td>
                {r?.skipped ? <td colSpan={middle} className="muted small">Skipped: {r.skipped}{s && !r.error && (pending(r) > 0 || s.reboot) && <div>Before that: {[pending(r) > 0 && plural(pending(r), 'update'), s.reboot && 'a reboot'].filter(Boolean).join(' and ')} pending</div>}</td>
                  : r?.error ? <td colSpan={middle} className="bad-text small token">{r.error}</td>
                    : !s ? <td colSpan={middle} className="muted small">Not checked yet</td>
                      : <>
                          <td>{s.packages === 0 ? !r.apt_error && <span className="muted small">{r.apt_supported === false ? 'no apt' : 'up to date'}</span>
                            : <span><span className="fold-word muted small">Packages: </span>{s.packages} {s.security > 0 && <span className="badge upd-security">{s.security} security</span>}</span>}
                            {r.apt_error && <div className="bad-text small token">{r.apt_error}</div>}</td>
                          {docker && <td>{r.docker && (r.docker_error ? <span className="bad-text small">{r.docker_error}</span>
                            : <span className="small"><span className="fold-word muted small">Containers: </span>{(r.containers ?? []).length} running
                                {s.images_outdated > 0 && <> · <span className="badge upd-avail">{s.images_outdated} outdated</span></>}
                                {(s.images_newer ?? 0) > 0 && <> · <span className="badge upd-avail">{plural(s.images_newer!, 'newer version')}</span></>}
                                {s.images_unknown > 0 && <span className="muted"> · {s.images_unknown} unknown</span>}</span>)}</td>}
                          {reboots && <td>{reboot && <span className="badge upd-reboot" title={reboot}><span><span className="fold-word">reboot </span>needed</span></span>}</td>}
                        </>}
                <td className="small muted"><span className="fold-word muted small">Checked: </span>{when(r?.skipped_at ?? r?.checked)}</td>
                <td className="fold-end" onClick={(e) => e.stopPropagation()}>
                  {can(m.name) && (onReboot || (ready && installable(r) > 0)) && <div className="vm-actions">
                    {onReboot && <button disabled={busy} aria-label={`Reboot ${m.name}…`} onClick={onReboot}>Reboot…</button>}
                    {ready && installable(r) > 0 && <button disabled={busy} aria-label={`Update ${m.name}…`} onClick={() => onUpdate(m.name)}>Update…</button>}
                  </div>}
                </td>
                <td className="fold-menu" onClick={(e) => e.stopPropagation()}>
                  {can(m.name) && <RowMenu of={m.name} entries={[
                    { label: 'Check for updates', icon: 'search', note: 'Reads what is pending and changes nothing', disabled: busy, onPick: () => onCheck(m.name) },
                    // the registry of an image may not answer Proxer and still have a newer one
                    ...(ready && !installable(r) ? [{ label: 'Update…', icon: 'updates', note: 'Nothing is known to be pending; you choose what to install', disabled: busy, onPick: () => onUpdate(m.name) }] : []),
                  ]} />}
                </td>
              </tr>
              {isOpen && r && <tr className="upd-detail"><td /><td colSpan={middle + 4}><Details r={r} host={m.kind === 'host'} reboot={reboot} /></td></tr>}
            </Fragment>
          )
        })}
      </tbody>
    </table>
  )
}

/** Updates of the NAS itself. Only shown: they are installed in the web interface of the NAS. Nothing without a NAS. */
export function NasUpdatesCard() {
  const [rows, setRows] = useState<NasUpdate[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [asking, setAsking] = useState(false)
  const load = (fresh = false) => api.nasUpdates(fresh).then((r) => { setRows(r.nas); setError(null) }).catch((e) => setError((e as Error).message))
  useEffect(() => { void load() }, [])
  const refresh = async () => { setAsking(true); await load(true); setAsking(false) }
  if (!error && !rows?.length) return null
  const n = rows?.filter((r) => r.available).length ?? 0
  const again = <button onClick={refresh} disabled={asking} title="Ask every NAS again now">{asking ? 'Asking…' : 'Check the NAS'}</button>
  const list = !!rows?.length && (
    <div className="table-wrap"><table className="table upd-table">
      <thead><tr><th>NAS</th><th>Installed</th><th>Update</th><th>Checked</th></tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id}>
            <td><a href={`#/storage/${encodeURIComponent(r.id)}`}><strong>{r.name}</strong></a></td>
            <td className="mono small">{r.version?.replace(/^TrueNAS-(SCALE-)?/, '') || '—'}</td>
            <td>{r.error ? <span className="bad-text small">{r.error}</span> : r.available
              ? <><span className="badge upd-avail">{r.available}</span> {r.url && <a className="small accent" href={r.url} target="_blank" rel="noreferrer">Release notes</a>}</>
              : <span className="ok-text small">up to date</span>}</td>
            <td className="small muted">{when(r.checked)}</td>
          </tr>
        ))}
      </tbody>
    </table></div>
  )
  if (!error && !n && !rows!.some((r) => r.error)) return <Fold title="NAS" note="up to date">{list}<p>{again}</p></Fold>
  return (
    <Card className="stack-gap" title={<>NAS {n > 0 && <span className="badge upd-avail">{plural(n, 'update')}</span>}</>}
      actions={again}>
      {error && <p className="bad-text small">The updates of the NAS could not be read: {error}</p>}
      {list}
      {n > 0 && <p className="muted small">Install it in the web interface of the NAS. Machines lose their shares while it restarts.</p>}
    </Card>
  )
}

/** Modules and images of the workspace that have a newer version in the hub. */
function HubUpdatesCard() {
  const { canWrite } = useRole()
  const [u, setU] = useState<HubUpdates | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [openImage, setOpenImage] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const load = () => api.hubUpdates().then((r) => { setU(r); setError(null) }).catch((e) => setError((e as Error).message))
  useEffect(() => { load() }, [])
  const refresh = async () => {
    setRefreshing(true); setNote(null)
    try { await api.hubRefresh(); await load() } catch (e) { setError((e as Error).message) } finally { setRefreshing(false) }
  }
  const n = u ? u.modules.length + u.images.length : 0
  const read = u ? `Hub read ${hubWhen(u.checked_at)}` : ''
  const again = <button onClick={refresh} disabled={refreshing} title="Read every hub index again now">{refreshing ? 'Reading…' : 'Check the hub'}</button>
  if (!error && !note && !n) return (
    <Fold id="hub-updates" title="Hub" note={u ? 'up to date' : 'Loading…'}>
      <p className="muted small">{u && 'Every module and image from the hub is at its newest version.'} {read}</p><p>{again}</p>
    </Fold>
  )
  return (
    <Card id="hub-updates" className="stack-gap" title={<>Hub {n > 0 && <span className="badge upd-avail">{plural(n, 'update')}</span>}</>}
      actions={<><span className="muted small">{read}</span>{again}</>}>
      {error && <p className="bad-text small">The hub updates could not be read: {error}</p>}
      {note && <p className="status-line ok-text" role="status">{note}</p>}
      {u && n === 0 && <p className="muted small">Every module and image from the hub is at its newest version.</p>}
      {u && n > 0 && (
        <table className="table fold upd-table">
          <thead><tr><th>From the hub</th><th>In the workspace</th><th>In the hub</th><th>State</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {u.modules.map((m) => (
              <tr key={`m-${m.id}`}>
                <td><a href={`#/modules/${encodeURIComponent(m.id)}`}><strong>{m.name}</strong></a> <Badge>module</Badge></td>
                <td className="small"><span className="fold-word muted small">In the workspace: </span><span className="mono">{m.installed}</span></td>
                <td className="small"><span className="fold-word muted small">In the hub: </span><span className="mono">{m.latest}</span></td>
                <td><HubStateBadge state={m.state} /></td>
                <td><div className="vm-actions"><button onClick={() => setOpen(m.id)}>{canWrite ? 'Review & update…' : 'Show changes'}</button></div></td>
              </tr>
            ))}
            {u.images.map((i) => (
              <tr key={`i-${i.id}`}>
                <td><a href="#/images"><strong>{i.name}</strong></a> <Badge>image</Badge></td>
                <td className="small"><span className="fold-word muted small">In the workspace: </span><span className="mono">{i.installed}</span></td>
                <td className="small"><span className="fold-word muted small">In the hub: </span><span className="mono">{i.latest}</span></td>
                <td><HubStateBadge state={i.state} what="image" /></td>
                <td><div className="vm-actions"><button onClick={() => setOpenImage(i.id)}>{canWrite ? 'Review & update…' : 'Show changes'}</button></div></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {open && <HubModuleDialog id={open} version={u?.modules.find((m) => m.id === open)?.latest} onClose={() => setOpen(null)}
        onDone={(msg) => { setOpen(null); setNote(msg); load() }} />}
      {openImage && <ImageUpdateDialog id={openImage} onClose={() => setOpenImage(null)} onDone={(msg) => { setOpenImage(null); setNote(msg); load() }} />}
    </Card>
  )
}

function Details({ r, host, reboot }: { r: UpdateReport; host: boolean; reboot: string | null }) {
  const { can } = useRole()
  const [taking, setTaking] = useState<UpdateContainer | null>(null)
  const take = can(r.vm) ? setTaking : undefined
  const pkgs = r.packages ?? []
  const stacks = r.stacks ?? []
  const loose = (r.containers ?? []).filter((c) => !c.project)
  const byName = Object.fromEntries((r.containers ?? []).map((c) => [c.name, c]))
  return (
    <div className="upd-details">
      <div>
        <h3 className="muted">apt packages ({pkgs.length})</h3>
        {pkgs.length === 0 ? <p className="muted small">Nothing to upgrade.</p> : (
          <table className="table upd-sub">
            <thead><tr><th>Package</th><th>Installed</th><th>Candidate</th><th>From</th></tr></thead>
            <tbody>
              {[...pkgs].sort((a, b) => Number(b.security) - Number(a.security) || a.name.localeCompare(b.name)).map((p) => (
                <tr key={p.name}>
                  <td><code>{p.name}</code> {p.security && <span className="badge upd-security">security</span>}</td>
                  <td className="mono small">{p.current ?? <span className="muted">new</span>}</td>
                  <td className="mono small">{p.candidate}</td>
                  <td className="muted small">{p.origin}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {(r.held ?? []).length > 0 && <p className="muted small">Held back by apt (phased or needs removals): {r.held!.join(', ')}</p>}
        {reboot && <p className="small"><span className="badge upd-reboot">reboot needed</span> {reboot}</p>}
      </div>
      {r.docker && (
        <div>
          <h3 className="muted">Docker</h3>
          {stacks.length === 0 && loose.length === 0 && <p className="muted small">No running containers.</p>}
          {stacks.map((st) => (
            <div key={st.name} className="upd-stack">
              <div className="row between center">
                <span><strong>{st.name}</strong> <span className="muted small">{st.working_dir ?? ''}</span></span>
                {st.outdated > 0 ? <span className="badge upd-avail">update available</span> : <span className="muted small">{st.status}</span>}
              </div>
              <ContainerTable items={st.containers.map((n) => byName[n]).filter(Boolean)} onTake={take} />
            </div>
          ))}
          {loose.length > 0 && (
            <div className="upd-stack">
              <span><strong>Other containers</strong> <span className="muted small">not in a compose stack; update them by hand</span></span>
              <ContainerTable items={loose} onTake={take} />
            </div>
          )}
        </div>
      )}
      {taking && <ImageVersionDialog machine={r.vm} host={host} container={taking} onClose={() => setTaking(null)} />}
    </div>
  )
}

function ContainerTable({ items, onTake }: { items: UpdateContainer[]; onTake?: (c: UpdateContainer) => void }) {
  return (
    <table className="table upd-sub upd-cts">
      <tbody>
        {items.map((c) => (
          <tr key={c.name}>
            <td><code>{c.name}</code><div className="mono small">{c.image}</div></td>
            <td><ContainerBadge c={c} />{c.note && c.status !== 'current' && <div className="muted small">{c.note}</div>}
              {!!c.newer?.length && <div className="upd-newer">
                <span className="badge upd-avail" title="Higher versions than the fixed one in use">{c.newer.map((n) => (n.major ? `${n.tag} (major)` : n.tag)).join(', ')}</span>
                {onTake && <button onClick={() => onTake(c)} aria-label={`Take over a newer version of ${c.name}`}>Take over…</button>}
              </div>}
              {c.version_note && <div className="muted small">Newer versions not known: {c.version_note}</div>}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function UpgradeDialog({ r, onClose }: { r: UpdateReport; onClose: () => void }) {
  const stacks = r.stacks ?? []
  const [apt, setApt] = useState((r.summary?.packages ?? 0) > 0)
  const [chosen, setChosen] = useState<Record<string, boolean>>(Object.fromEntries(stacks.map((s) => [s.name, s.outdated > 0])))
  const [prune, setPrune] = useState(true)
  const [reboot, setReboot] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const picked = stacks.filter((s) => chosen[s.name]).map((s) => s.name)

  const start = async () => {
    setError(null)
    try {
      const j = await api.startJob('upgrade', r.vm, { apt, docker: picked.length > 0, stacks: picked, prune, reboot })
      go(`/jobs/${j.id}`)
    } catch (e) { setError((e as Error).message) }
  }

  return (
    <Modal className="upd-modal" title={`Update ${r.vm}`} onClose={onClose}>
          <ErrorBox error={error} />
          <div className="stack">
            <label className="check">
              <input type="checkbox" checked={apt} disabled={!r.apt_supported} onChange={(e) => setApt(e.target.checked)} />
              <span>apt packages <span className="muted small">({r.summary?.packages ?? 0} pending{r.summary?.security ? `, ${r.summary.security} security` : ''}; <code>apt-get upgrade --with-new-pkgs</code>, never removes packages)</span></span>
            </label>
            {stacks.length > 0 && (
              <div>
                <div className="field-label">Docker compose stacks <span className="muted small">(<code>docker compose pull</code> + <code>up -d</code>)</span></div>
                {stacks.map((s) => (
                  <label key={s.name} className="check upd-indent">
                    <input type="checkbox" checked={!!chosen[s.name]} onChange={(e) => setChosen((c) => ({ ...c, [s.name]: e.target.checked }))} />
                    <span><code>{s.name}</code> {s.outdated > 0 ? <Badge>{s.outdated} outdated</Badge> : <span className="muted small">up to date or unknown</span>}</span>
                  </label>
                ))}
                <label className="check upd-indent">
                  <input type="checkbox" checked={prune} disabled={picked.length === 0} onChange={(e) => setPrune(e.target.checked)} />
                  <span className="small">Remove dangling images afterwards (<code>docker image prune -f</code>)</span>
                </label>
              </div>
            )}
            <label className="check">
              <input type="checkbox" checked={reboot} onChange={(e) => setReboot(e.target.checked)} />
              <span>Reboot if required afterwards {r.reboot_required && <span className="badge upd-reboot">required now</span>}</span>
            </label>
          </div>
          <div className="row gap" style={{ marginTop: 16, justifyContent: 'flex-end' }}>
            <button onClick={onClose}>Cancel</button>
            <button className="primary" disabled={!apt && picked.length === 0 && !reboot} onClick={start}>Update</button>
          </div>
    </Modal>
  )
}

/** Update every running machine, staged: the pilot first, its health check, then the others one by one. */
function StagedDialog({ pilots, machines, reports, hosts, onClose }: { pilots: string[]; machines: string[]; reports: Record<string, UpdateReport>; hosts: boolean; onClose: () => void }) {
  const [pilot, setPilot] = useState(pilots[0])
  const [timeout, setTimeout_] = useState(120)
  const [apt, setApt] = useState(true)
  const [docker, setDocker] = useState(true)
  const [reboot, setReboot] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const rest = machines.filter((m) => m !== pilot)
  const valid = Number.isInteger(timeout) && timeout >= 10 && timeout <= 1800

  const start = async () => {
    setError(null); setBusy(true)
    try {
      const j = await api.startJob('upgrade', null, { all: true, pilot, health_timeout: timeout, apt, docker, reboot })
      go(`/jobs/${j.id}`)
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }

  return (
    <Modal className="upd-modal" title="Update all machines, staged" onClose={onClose}>
      <ErrorBox error={error} />
      <div className="stack">
        <p className="muted small">The pilot goes first. The others follow one by one, each once the services of the one before are up again. The first failure stops the run. <DocsLink to="stagedUpdate" /></p>
        <Field label="Pilot machine" hint="A machine whose failure hurts least">
          <select value={pilot} onChange={(e) => setPilot(e.target.value)}>
            {pilots.map((p) => <option key={p} value={p}>{p}{pending(reports[p]) ? ` (${pending(reports[p])} pending)` : ''}</option>)}
          </select>
        </Field>
        <Field label="Health check (seconds)" hint="Until its services are up again, 10 to 1800">
          <input type="number" min={10} max={1800} value={timeout} onChange={(e) => setTimeout_(Number(e.target.value))} />
        </Field>
        <div>
          <div className="field-label">Then, one by one</div>
          <p className="small upd-staged-rest">{rest.length ? rest.map((m) => <code key={m}>{m}</code>) : <span className="muted">No other machine: only the pilot is updated and checked.</span>}</p>
        </div>
        <label className="check"><input type="checkbox" checked={apt} onChange={(e) => setApt(e.target.checked)} /> <span>apt packages <span className="muted small">(<code>apt-get upgrade --with-new-pkgs</code>)</span></span></label>
        <label className="check"><input type="checkbox" checked={docker} onChange={(e) => setDocker(e.target.checked)} /> <span>Docker compose stacks <span className="muted small">(every stack: <code>docker compose pull</code> + <code>up -d</code>)</span></span></label>
        <label className="check"><input type="checkbox" checked={reboot} onChange={(e) => setReboot(e.target.checked)} /> <span>Reboot if required afterwards <span className="muted small">(without it a new kernel is neither running nor checked){hosts && '. Physical hosts are updated, not rebooted'}</span></span></label>
      </div>
      <div className="row gap" style={{ marginTop: 16, justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy || !valid || (!apt && !docker && !reboot)} onClick={start}>Update {pilot} first</button>
      </div>
    </Modal>
  )
}
