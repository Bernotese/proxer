import { Fragment, useEffect, useState } from 'react'
import { api } from '../api'
import { Badge, Card, ErrorBox, Field, Modal } from '../components/ui'
import { followJob } from '../followJob'
import { useRole } from '../me'
import { machineHref } from '../machines'
import { go } from '../router'
import { Icon } from '../components/icons'
import type { ContainerStatus, MachineRef, UpdateContainer, UpdateReport, VulnReport } from '../types'
import Vulnerabilities from './Vulns'

const when = (t?: number | null) => (t ? new Date(t * 1000).toLocaleString() : '—')
const STATUS_LABEL: Record<ContainerStatus, string> = {
  current: 'up to date', outdated: 'update available', recreate: 'newer image pulled', pinned: 'pinned',
  local: 'local build', unknown: 'unknown',
}
const pending = (r?: UpdateReport) => (r?.summary ? r.summary.packages + r.summary.images_outdated : 0)

/** Small badges for a machine card: "12 updates", "3 security", "reboot". Empty when nothing is pending. */
export function UpdateBadges({ report }: { report?: UpdateReport }) {
  const s = report?.summary
  if (!s || report?.error) return null
  const n = pending(report)
  if (n === 0 && !s.reboot) return null
  return (
    <div className="upd-card-row">
      {n > 0 && <a href="#/updates" className={`badge upd-badge ${s.security ? 'upd-security' : ''}`}
        title={`${s.packages} package(s)${s.security ? `, ${s.security} security` : ''}, ${s.images_outdated} container image(s)`}>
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
  const [reports, setReports] = useState<Record<string, UpdateReport>>({})
  const [vulns, setVulns] = useState<Record<string, VulnReport>>({})
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [error, setError] = useState<string | null>(null)
  const [checking, setChecking] = useState<{ job: string; target: string | null } | null>(null)
  const [lost, setLost] = useState(false)
  const [dialog, setDialog] = useState<string | null>(null)
  const [staged, setStaged] = useState(false)
  const { canWrite, can } = useRole()

  const load = () => Promise.all([api.machines(), api.updates(), api.vulns()])
    .then(([v, u, x]) => { setVms(v); setReports(u.vms); setVulns(x.vms) }).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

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

  const all = Object.values(reports).filter((r) => r.summary && !r.error)
  // A pilot has to be a machine the last check reached; the run then takes every other running machine.
  const pilots = vms.filter((v) => reports[v.name]?.summary && !reports[v.name].error).map((v) => v.name)
  const reachable = vms.filter((v) => !reports[v.name]?.skipped).map((v) => v.name)
  const sum = (f: (r: UpdateReport) => number) => all.reduce((n, r) => n + f(r), 0)
  const tiles: [string, number | string, string][] = [
    ['Machines checked', `${all.length} / ${vms.length}`, ''],
    ['Packages pending', sum((r) => r.summary!.packages), sum((r) => r.summary!.packages) ? 'upd-tile-warn' : ''],
    ['Security updates', sum((r) => r.summary!.security), sum((r) => r.summary!.security) ? 'upd-tile-bad' : ''],
    ['Reboots needed', sum((r) => (r.summary!.reboot ? 1 : 0)), sum((r) => (r.summary!.reboot ? 1 : 0)) ? 'upd-tile-warn' : ''],
    ['Container images outdated', sum((r) => r.summary!.images_outdated), sum((r) => r.summary!.images_outdated) ? 'upd-tile-warn' : ''],
  ]

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Updates</h1>
          <p className="muted">Pending apt packages, newer container images and known vulnerabilities on each running machine, read over SSH. Nothing is pulled or installed until you update.</p>
        </div>
        <div className="row gap center">
          {checking && <span className="muted small">Checking{checking.target ? ` ${checking.target}` : ''}… <a href={`#/jobs/${checking.job}`}>log</a>
            {lost && <> <Badge tone="bad" title="The run goes on in Proxer. This page asks again with a growing pause and reloads the results when the run has ended.">connection lost, retrying…</Badge></>}</span>}
          {canWrite && <button disabled={!!checking || pilots.length === 0} title="Update one machine first, check that its services are up again, and only then the others" onClick={() => setStaged(true)}>Update all…</button>}
          {canWrite && <button className="primary" disabled={!!checking} title="Read pending updates from every running machine (changes nothing on them)" onClick={() => check(null)}>Check all for updates</button>}
        </div>
      </header>
      <ErrorBox error={error} />
      <div className="upd-tiles">
        {tiles.map(([label, value, cls]) => (
          <div key={label} className={`upd-tile ${cls}`}><span className="upd-tile-value">{value}</span><span className="muted small">{label}</span></div>
        ))}
      </div>
      <Card>
        {vms.length === 0 ? <p className="muted">No machines yet.</p> : (
          <div className="table-wrap"><table className="table upd-table">
            <thead><tr><th /><th>Machine</th><th>Packages</th><th>Containers</th><th>Reboot</th><th>Checked</th><th /></tr></thead>
            <tbody>
              {vms.map((vm) => {
                const r = reports[vm.name]
                const s = r?.summary
                const isOpen = !!open[vm.name] && !!s
                return (
                  <Fragment key={vm.name}>
                    <tr className={s ? 'upd-row' : ''} onClick={() => s && setOpen((o) => ({ ...o, [vm.name]: !o[vm.name] }))}>
                      <td className="upd-caret muted">{s && <button className="icon-btn" aria-expanded={isOpen} aria-label={`${isOpen ? 'Hide' : 'Show'} details for ${vm.name}`}
                        onClick={(e) => { e.stopPropagation(); setOpen((o) => ({ ...o, [vm.name]: !o[vm.name] })) }}><Icon name={isOpen ? 'down' : 'right'} size={14} /></button>}</td>
                      <td><a href={machineHref(vm.name, vm.kind)} onClick={(e) => e.stopPropagation()}><strong>{vm.name}</strong></a>{vm.kind === 'host' && <> <Badge>host</Badge></>}{r?.os && <div className="muted small">{r.os}</div>}</td>
                      {r?.error ? <td colSpan={3} className="bad-text small">{r.error}</td>
                        : !s ? <td colSpan={3} className="muted small">{r?.skipped ? `Skipped: ${r.skipped}` : 'Not checked yet'}</td>
                          : <>
                              <td>
                                {s.packages === 0 ? <span className="ok-text small">up to date</span>
                                  : <span>{s.packages} {s.security > 0 && <span className="badge upd-security">{s.security} security</span>}</span>}
                                {r.apt_error && <div className="bad-text small">{r.apt_error}</div>}
                              </td>
                              <td>
                                {!r.docker ? <span className="muted small">no docker</span>
                                  : r.docker_error ? <span className="bad-text small">{r.docker_error}</span>
                                    : <span className="small">{(r.containers ?? []).length} running
                                        {s.images_outdated > 0 && <> · <span className="badge upd-avail">{s.images_outdated} outdated</span></>}
                                        {s.images_unknown > 0 && <span className="muted"> · {s.images_unknown} unknown</span>}</span>}
                              </td>
                              <td>{s.reboot ? <span className="badge upd-reboot">required</span> : <span className="muted small">no</span>}</td>
                            </>}
                      <td className="small muted">{when(r?.checked ?? r?.skipped_at)}</td>
                      <td onClick={(e) => e.stopPropagation()}>
                        {can(vm.name) && <div className="vm-actions">
                          <button disabled={!!checking} title="Read pending updates from this machine (changes nothing on it)" onClick={() => check(vm.name)}>Check for updates</button>
                          <button disabled={!!checking || !s} onClick={() => setDialog(vm.name)}>Update…</button>
                        </div>}
                      </td>
                    </tr>
                    {isOpen && r && <tr className="upd-detail"><td /><td colSpan={6}><Details r={r} /></td></tr>}
                  </Fragment>
                )
              })}
            </tbody>
          </table></div>
        )}
      </Card>
      <div className="stack vul-wrap"><Vulnerabilities reports={vulns} busy={!!checking} onStarted={load} /></div>
      {staged && <StagedDialog pilots={pilots} machines={reachable} reports={reports} onClose={() => setStaged(false)} />}
      {dialog && reports[dialog] && <UpgradeDialog r={reports[dialog]} onClose={() => setDialog(null)} />}
    </>
  )
}

function Details({ r }: { r: UpdateReport }) {
  const pkgs = r.packages ?? []
  const stacks = r.stacks ?? []
  const loose = (r.containers ?? []).filter((c) => !c.project)
  const byName = Object.fromEntries((r.containers ?? []).map((c) => [c.name, c]))
  return (
    <div className="upd-details">
      <div>
        <h4 className="muted">apt packages ({pkgs.length})</h4>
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
        {r.reboot_required && <p className="small"><span className="badge upd-reboot">reboot required</span> {(r.reboot_packages ?? []).join(', ')}</p>}
      </div>
      {r.docker && (
        <div>
          <h4 className="muted">Docker</h4>
          {stacks.length === 0 && loose.length === 0 && <p className="muted small">No running containers.</p>}
          {stacks.map((st) => (
            <div key={st.name} className="upd-stack">
              <div className="row between center">
                <span><strong>{st.name}</strong> <span className="muted small">{st.working_dir ?? ''}</span></span>
                {st.outdated > 0 ? <span className="badge upd-avail">update available</span> : <span className="muted small">{st.status}</span>}
              </div>
              <ContainerTable items={st.containers.map((n) => byName[n]).filter(Boolean)} />
            </div>
          ))}
          {loose.length > 0 && (
            <div className="upd-stack">
              <span><strong>Other containers</strong> <span className="muted small">not in a compose stack; update them by hand</span></span>
              <ContainerTable items={loose} />
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function ContainerTable({ items }: { items: UpdateContainer[] }) {
  return (
    <table className="table upd-sub">
      <tbody>
        {items.map((c) => (
          <tr key={c.name}>
            <td><code>{c.name}</code></td>
            <td className="mono small">{c.image}</td>
            <td><ContainerBadge c={c} />{c.note && c.status !== 'current' && <div className="muted small">{c.note}</div>}</td>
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
function StagedDialog({ pilots, machines, reports, onClose }: { pilots: string[]; machines: string[]; reports: Record<string, UpdateReport>; onClose: () => void }) {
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
        <p className="muted small">The pilot is updated first. Proxer then asks it until its services are up again: the system has finished starting, no unit failed that was fine before, and every container that ran before runs again. Only then the other machines follow, one by one, each with the same check. The first machine that fails stops the run, and the machines after it are not touched.</p>
        <Field label="Pilot machine" hint="A machine whose failure hurts least, for example a test machine">
          <select value={pilot} onChange={(e) => setPilot(e.target.value)}>
            {pilots.map((p) => <option key={p} value={p}>{p}{pending(reports[p]) ? ` (${pending(reports[p])} pending)` : ''}</option>)}
          </select>
        </Field>
        <Field label="Health check (seconds)" hint="How long a machine may take until its services are up again (10 to 1800)">
          <input type="number" min={10} max={1800} value={timeout} onChange={(e) => setTimeout_(Number(e.target.value))} />
        </Field>
        <div>
          <div className="field-label">Then, one by one</div>
          <p className="small upd-staged-rest">{rest.length ? rest.map((m) => <code key={m}>{m}</code>) : <span className="muted">No other machine: only the pilot is updated and checked.</span>}</p>
        </div>
        <label className="check"><input type="checkbox" checked={apt} onChange={(e) => setApt(e.target.checked)} /> <span>apt packages <span className="muted small">(<code>apt-get upgrade --with-new-pkgs</code>)</span></span></label>
        <label className="check"><input type="checkbox" checked={docker} onChange={(e) => setDocker(e.target.checked)} /> <span>Docker compose stacks <span className="muted small">(every stack: <code>docker compose pull</code> + <code>up -d</code>)</span></span></label>
        <label className="check"><input type="checkbox" checked={reboot} onChange={(e) => setReboot(e.target.checked)} /> <span>Reboot if required afterwards <span className="muted small">(without it a new kernel is not running yet, and the health check cannot see what it would break)</span></span></label>
      </div>
      <div className="row gap" style={{ marginTop: 16, justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy || !valid || (!apt && !docker && !reboot)} onClick={start}>Update {pilot} first</button>
      </div>
    </Modal>
  )
}
