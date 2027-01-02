import { Fragment, useMemo, useState, type ReactNode } from 'react'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { Badge, Card, ErrorBox, Modal, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { plural } from '../hub'
import { go } from '../router'
import { useRole } from '../me'
import type { VulnFinding, VulnReport, VulnSeverity } from '../types'
import { stampOf } from '../time'
import { byUpdate, counts, FIX_LABEL, FIX_TONE, fixes, kernelGroups, packageGroups, rank, scanErrors, SEV, withoutMeta, worst, type KernelGroup, type PackageGroup } from '../vulnList'

const SEV_TONE: Record<VulnSeverity, Tone> = { critical: 'bad', high: 'bad', medium: 'warn', low: 'off', negligible: 'off', unknown: 'off' }
const osvLink = (id: string) => `https://osv.dev/vulnerability/${encodeURIComponent(id)}`
const PAGE = 30

/** One proposed update, Renovate style: a package (or an image) and the advisories the update closes. */
type Proposal = { key: string; kind: 'apt' | 'stack'; title: string; from: string; to: string; findings: VulnFinding[]; packages: string[]; stacks: string[]; modules: string[] }

function proposals(r: VulnReport): Proposal[] {
  const out = new Map<string, Proposal>()
  for (const f of r.findings) {
    if (f.fix === 'fixable') {
      // a kernel fix is a new kernel: what is upgraded is the meta package that brings it
      const k = f.kernel ? 'apt:kernel' : `apt:${f.package}`
      const p = out.get(k) ?? { key: k, kind: 'apt', title: f.kernel ? `Linux kernel (${(f.upgrade ?? []).join(', ')})` : f.package, from: f.version, to: f.candidate ?? f.fixed ?? '', findings: [], packages: [], stacks: [], modules: [] }
      p.findings.push(f)
      p.packages = [...new Set([...p.packages, ...(f.upgrade ?? f.binaries)])]
      p.modules = [...new Set([...p.modules, ...(f.modules ?? [])])]
      out.set(k, p)
    } else if (f.fix === 'image-update' && f.image) {
      const img = r.images.find((i) => i.image === f.image)
      const k = `img:${f.image}`
      const p = out.get(k) ?? { key: k, kind: 'stack', title: f.image, from: 'running image', to: 'newer image of the tag', findings: [], packages: [], stacks: img?.stacks ?? [], modules: [] }
      p.findings.push(f)
      out.set(k, p)
    }
  }
  return [...out.values()].sort((a, b) => rank(worst(a.findings)) - rank(worst(b.findings)) || b.findings.length - a.findings.length)
}

/** The head of the columns `<SevCells>` fills. */
function SevHead({ lower = true }: { lower?: boolean }) {
  return <><th className="vul-n">Critical</th><th className="vul-n">High</th><th className="vul-n">Medium</th>{lower && <th className="vul-n">Lower</th>}</>
}

/** The numbers by severity, one column each. A zero is left out: what is there stands out. */
function SevCells({ of, lower = true }: { of: VulnFinding[]; lower?: boolean }) {
  const c = counts(of)
  return (
    <>
      {(['critical', 'high', 'medium'] as const).map((s) => <td key={s} className={`vul-n sev-${s}`}>{c[s] > 0 && <>{c[s]}<span className="fold-word"> {s}</span></>}</td>)}
      {lower && <td className="vul-n sev-lower" title={c.lowerText || undefined}>{c.lower > 0 && <>{c.lower}<span className="fold-word"> lower</span></>}</td>}
    </>
  )
}

function Caret({ open, of }: { open: boolean; of: string }) {
  return <td className="upd-caret muted"><button className="icon-btn" aria-expanded={open} aria-label={`${open ? 'Hide' : 'Show'} details for ${of}`}><Icon name={open ? 'down' : 'right'} size={14} /></button></td>
}

/** The names of the machines of a row; a long list is cut and complete in the details. */
function Machines({ names, all }: { names: string[]; all?: boolean }) {
  const shown = all ? names : names.slice(0, 4)
  return (
    <span className="vul-machines">
      {shown.map((n) => <strong key={n} className="token">{n}</strong>)}
      {names.length > shown.length && <span className="muted small">and {names.length - shown.length} more</span>}
    </span>
  )
}

/** The single advisories behind a row, the worst first. */
function Advisories({ of }: { of: VulnFinding[] }) {
  const [limit, setLimit] = useState(PAGE)
  return (
    <>
      <table className="table fold upd-sub vul-advisories"><tbody>
        {of.slice(0, limit).map((f) => (
          <tr key={f.id}>
            <td><Badge tone={SEV_TONE[f.severity]}>{f.severity}</Badge>{f.score != null && <span className="muted small"> {f.score.toFixed(1)}</span>}</td>
            <td className="mono small"><a href={osvLink(f.id)} target="_blank" rel="noreferrer">{f.cve ?? f.id}</a></td>
            <td className="small">{f.summary}</td>
            <td className="small">{FIX_LABEL[f.fix]}{f.fixed && <div className="muted">fixed in <span className="mono token">{f.fixed}</span></div>}</td>
          </tr>
        ))}
      </tbody></table>
      {of.length > limit && <p className="muted small">The {limit} worst of {of.length}. <button className="link small" onClick={() => setLimit((n) => n + 200)}>Show {Math.min(200, of.length - limit)} more</button></p>}
    </>
  )
}

/** The vulnerability part of the Updates page: totals, proposed updates per machine, the kernels, every finding. */
export default function Vulnerabilities({ reports, busy, onStarted, rebooter }: {
  reports: Record<string, VulnReport>; busy: boolean; onStarted: () => void
  /** what opens the question before a reboot of this machine; undefined when it cannot be rebooted from here */
  rebooter?: (vm: string) => (() => void) | undefined
}) {
  const [minSev, setMinSev] = useState<VulnSeverity>('medium')
  const [onlyFix, setOnlyFix] = useState(false)
  const [q, setQ] = useState('')
  const [confirm, setConfirm] = useState<{ vm: string; props: Proposal[] } | null>(null)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [limit, setLimit] = useState(50)
  const list = useMemo(() => Object.values(reports), [reports])
  // kernel findings have their own card: thousands per machine would bury everything else
  const all = useMemo(() => list.flatMap((r) => r.findings.filter((f) => !f.kernel).map((f) => ({ ...f, vm: r.vm }))), [list])
  const kernels = useMemo(() => kernelGroups(list), [list])
  const offers = useMemo(() => list.map((r) => ({ r, props: proposals(r) })).filter((x) => x.props.length)
    .sort((a, b) => rank(worst(a.props.flatMap((p) => p.findings))) - rank(worst(b.props.flatMap((p) => p.findings))) || a.r.vm.localeCompare(b.r.vm)), [list])
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return packageGroups(all.filter((f) => rank(f.severity) <= rank(minSev) && (!onlyFix || byUpdate(f))
      && (!needle || [f.id, f.cve, f.package, f.vm, f.image, f.summary].some((x) => x && x.toLowerCase().includes(needle)))))
  }, [all, minSev, onlyFix, q])
  const toggle = (k: string) => setOpen((o) => ({ ...o, [k]: !o[k] }))

  if (list.length === 0) {
    return (
      <Card title="Known vulnerabilities">
        <p className="muted">No scan yet. <strong>Check all for updates</strong> compares packages and container images with OSV.dev. <DocsLink to="vulnerabilities" /></p>
      </Card>
    )
  }
  const lower = rank(minSev) > rank('medium')
  const errors = scanErrors(list)
  return (
    <>
      <Card title="Known vulnerabilities" actions={<span className="muted small">source: <a href="https://osv.dev" target="_blank" rel="noreferrer">OSV.dev</a></span>}>
        <div className="vul-sev">
          {SEV.slice(0, 4).map((s) => (
            <button key={s} className={`vul-sev-tile sev-${s}${minSev === s ? ' sel' : ''}`} aria-pressed={minSev === s} onClick={() => setMinSev(s)} title={`List ${s} and worse under Findings`}>
              <span className="upd-tile-value">{all.filter((f) => f.severity === s).length}</span><span className="small">{s}</span>
            </button>
          ))}
          <button className={`vul-sev-tile sev-fix${onlyFix ? ' sel' : ''}`} aria-pressed={onlyFix} onClick={() => setOnlyFix((x) => !x)} title="List only what an update fixes now">
            <span className="upd-tile-value">{all.filter(byUpdate).length}</span><span className="small">fixable by an update</span>
          </button>
        </div>
        <p className="muted small vul-note">In packages and container images. The kernel counts on its own below. <DocsLink to="vulnerabilities" /></p>
        {errors.length > 0 && <div className="warn small">{errors.map((e) => <div key={e.machines[0]}><strong>{e.machines.join(', ')}</strong>: {e.error}{e.at ? ` (scan failed ${stampOf(e.at)}, shown is the last good one)` : ''}</div>)}</div>}
      </Card>

      <Card title="Proposed updates" actions={<span className="muted small">nothing is installed until you confirm</span>}>
        {offers.length === 0 ? <p className="muted">No update available that fixes a known vulnerability.</p> : (
          <table className="table fold vul-table">
            <thead><tr><th><span className="sr-only">Select or open</span></th><th>Machine</th><SevHead /><th>Updates</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>{offers.map(({ r, props }) => <OfferRow key={r.vm} r={r} props={props} busy={busy} open={!!open[`offer|${r.vm}`]} onToggle={() => toggle(`offer|${r.vm}`)} onInstall={() => setConfirm({ vm: r.vm, props })} />)}</tbody>
          </table>
        )}
      </Card>

      {kernels.length > 0 && (
        <Card title="Linux kernel" actions={<span className="muted small">only the running kernel counts</span>}>
          <table className="table fold vul-table">
            <thead><tr><th><span className="sr-only">Select or open</span></th><th>Kernel</th><th>Machines</th><SevHead /><th>What to do</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>{kernels.map((g) => <KernelRow key={g.key} g={g} busy={busy} rebooter={rebooter} open={!!open[`kernel|${g.key}`]} onToggle={() => toggle(`kernel|${g.key}`)} />)}</tbody>
          </table>
        </Card>
      )}

      <Card title={`Findings (${rows.reduce((n, g) => n + g.findings.length * g.machines.length, 0)})`} actions={
        <div className="row gap center wrap vul-filter">
          <select value={minSev} onChange={(e) => setMinSev(e.target.value as VulnSeverity)} aria-label="Minimum severity">
            {SEV.map((s) => <option key={s} value={s}>{s === 'unknown' ? 'all' : s === 'critical' ? s : `${s} and worse`}</option>)}
          </select>
          <label className="check small"><input type="checkbox" checked={onlyFix} onChange={(e) => setOnlyFix(e.target.checked)} /> fixable only</label>
          <input className="log-filter" aria-label="Filter the vulnerabilities" placeholder="CVE, package, machine…" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      }>
        {rows.length === 0 ? <p className="muted">Nothing matches.</p> : (
          <table className="table fold vul-table">
            <thead><tr><th><span className="sr-only">Select or open</span></th><th>Package</th><th>Where</th><SevHead lower={lower} /><th>Fix</th></tr></thead>
            <tbody>{rows.slice(0, limit).map((g) => <PackageRow key={g.key} g={g} lower={lower} open={!!open[g.key]} onToggle={() => toggle(g.key)} />)}</tbody>
          </table>
        )}
        {rows.length > limit && <p className="muted small">Showing the {limit} worst of {rows.length} packages. <button className="link small" onClick={() => setLimit((n) => n + 100)}>Show 100 more</button></p>}
      </Card>
      {confirm && <FixDialog vm={confirm.vm} props={confirm.props} onClose={() => setConfirm(null)} onStarted={onStarted} />}
    </>
  )
}

function Row({ open, onToggle, of, span, children, details }: { open: boolean; onToggle: () => void; of: string; span: number; children: ReactNode; details: ReactNode }) {
  return (
    <Fragment>
      <tr className="upd-row" onClick={onToggle}><Caret open={open} of={of} />{children}</tr>
      {open && <tr className="upd-detail"><td /><td colSpan={span}>{details}</td></tr>}
    </Fragment>
  )
}

function OfferRow({ r, props, busy, open, onToggle, onInstall }: { r: VulnReport; props: Proposal[]; busy: boolean; open: boolean; onToggle: () => void; onInstall: () => void }) {
  const { can } = useRole()
  const names = props.map((p) => (p.key === 'apt:kernel' ? 'Linux kernel' : p.title))
  return (
    <Row open={open} onToggle={onToggle} of={`the updates of ${r.vm}`} span={7} details={
      <table className="table fold upd-sub vul-table">
        <thead><tr><th>Update</th><SevHead /><th>Closes</th></tr></thead>
        <tbody>
          {props.map((p) => (
            <tr key={p.key}>
              <td><strong className="token">{p.title}</strong> {p.kind === 'stack' && <span className="chip">image</span>}
                <div className="small token"><span className="muted">{p.from}</span> → {p.to}</div>
                {p.modules.length > 0 && <div className="muted small">from module {p.modules.join(', ')}</div>}
                {p.stacks.length > 0 && <div className="muted small">stack {p.stacks.join(', ')}</div>}
                {p.kind === 'stack' && p.stacks.length === 0 && <div className="warn-text small">not in a compose stack: update by hand</div>}</td>
              <SevCells of={p.findings} />
              <td className="muted small">{p.findings.slice(0, 3).map((f) => f.cve ?? f.id).join(', ')}{p.findings.length > 3 ? ` and ${p.findings.length - 3} more` : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    }>
      <td><Machines names={[r.vm]} />{r.os && <div className="muted small">{r.os}</div>}</td>
      <SevCells of={props.flatMap((p) => p.findings)} />
      <td className="small"><span className="token">{names.slice(0, 3).join(', ')}</span>{names.length > 3 && <span className="muted"> and {names.length - 3} more</span>}</td>
      <td className="fold-end" onClick={(e) => e.stopPropagation()}>{can(r.vm) && <button disabled={busy} onClick={onInstall}>Install {plural(props.length, 'fix', 'fixes')}…</button>}</td>
    </Row>
  )
}

function KernelRow({ g, busy, rebooter, open, onToggle }: { g: KernelGroup; busy: boolean; rebooter?: (vm: string) => (() => void) | undefined; open: boolean; onToggle: () => void }) {
  const { kernel, machines, findings, todo } = g
  const reboots = kernel.reboot ? machines.map((n) => ({ n, run: rebooter?.(n) })).filter((x) => x.run) : []
  const noMeta = withoutMeta(kernel)
  return (
    <Row open={open} onToggle={onToggle} of={`kernel ${kernel.running} on ${machines.join(', ')}`} span={8} details={<>
      {machines.length > 4 && <p className="small"><Machines names={machines} all /></p>}
      {noMeta && <p className="small">Install <code>{g.os.startsWith('Debian') ? 'linux-image-amd64' : 'linux-image-generic'}</code>: this package brings every new kernel.</p>}
      {findings.length ? <Advisories of={findings} /> : <p className="muted small">No advisory is known for this kernel{todo.label === 'not assessed' ? ', because it was not compared' : ''}.</p>}
    </>}>
      <td><span className="token">{kernel.running}</span>{g.os && <div className="muted small">{g.os}</div>}</td>
      <td><Machines names={machines} /></td>
      <SevCells of={findings} />
      <td><Badge tone={todo.tone}>{todo.label}</Badge>{todo.note && <div className="muted small">{todo.note}</div>}
        {noMeta && <div className="warn-text small">No kernel meta package: updates bring no new kernel</div>}</td>
      <td className="fold-end" onClick={(e) => e.stopPropagation()}>{reboots.length > 0 && <div className="vm-actions vul-reboots">
        {reboots.map(({ n, run }) => <button key={n} disabled={busy} aria-label={`Reboot ${n}…`} onClick={run}><Icon name="reboot" />Reboot{machines.length > 1 ? ` ${n}` : ''}…</button>)}</div>}</td>
    </Row>
  )
}

function PackageRow({ g, lower, open, onToggle }: { g: PackageGroup; lower: boolean; open: boolean; onToggle: () => void }) {
  const f0 = g.findings[0]
  const [first, ...others] = fixes(g.findings)
  return (
    <Row open={open} onToggle={onToggle} of={f0.package} span={lower ? 7 : 6} details={<>
      {g.machines.length > 4 && <p className="small"><Machines names={g.machines} all /></p>}
      <Advisories of={g.findings} />
    </>}>
      <td><strong className="token">{f0.package}</strong><div className="muted small token">{f0.version}</div>{f0.modules?.length ? <div className="muted small">module {f0.modules.join(', ')}</div> : null}</td>
      <td><Machines names={g.machines} />{f0.target === 'image' && <div className="muted small token">image {f0.image}</div>}</td>
      <SevCells of={g.findings} lower={lower} />
      <td><Badge tone={FIX_TONE[first.fix]}>{FIX_LABEL[first.fix]}</Badge>
        {others.length > 0 && <div className="muted small">{others.map((x) => `${x.n} more: ${FIX_LABEL[x.fix]}`).join(', ')}</div>}</td>
    </Row>
  )
}

function FixDialog({ vm, props, onClose, onStarted }: { vm: string; props: Proposal[]; onClose: () => void; onStarted: () => void }) {
  const [chosen, setChosen] = useState<Record<string, boolean>>(Object.fromEntries(props.map((p) => [p.key, p.kind === 'apt' || p.stacks.length > 0])))
  const [reboot, setReboot] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const picked = props.filter((p) => chosen[p.key])
  const packages = [...new Set(picked.filter((p) => p.kind === 'apt').flatMap((p) => p.packages))].sort()
  const stacks = [...new Set(picked.filter((p) => p.kind === 'stack').flatMap((p) => p.stacks))].sort()
  const start = async () => {
    setError(null)
    try {
      const j = await api.startJob('upgrade', vm, { apt: packages.length > 0, packages, docker: stacks.length > 0, stacks, prune: true, reboot })
      onStarted(); go(`/jobs/${j.id}`)
    } catch (e) { setError((e as Error).message) }
  }
  return (
    <Modal className="upd-modal" title={`Install security fixes on ${vm}`} onClose={onClose}>
      <ErrorBox error={error} />
      <div className="stack-tight">
        {props.map((p) => (
          <label key={p.key} className="check">
            <input type="checkbox" checked={!!chosen[p.key]} disabled={p.kind === 'stack' && p.stacks.length === 0} onChange={(e) => setChosen((c) => ({ ...c, [p.key]: e.target.checked }))} />
            <span><code>{p.title}</code> <span className="muted small">{p.kind === 'apt' ? `${p.from} → ${p.to}` : `stack ${p.stacks.join(', ') || '(none)'}`} · closes {p.findings.length}</span></span>
          </label>
        ))}
        <label className="check" style={{ marginTop: 8 }}><input type="checkbox" checked={reboot} onChange={(e) => setReboot(e.target.checked)} /> Reboot afterwards if the guest asks for it (kernel, libc)</label>
      </div>
      <p className="muted small">Runs as one <code>upgrade</code> run: {packages.length > 0 && <><code>apt-get install --only-upgrade {packages.join(' ')}</code></>}
        {packages.length > 0 && stacks.length > 0 && ', then '}{stacks.length > 0 && <>compose pull + up for {stacks.join(', ')}</>}. Afterwards the machine is checked and scanned again.</p>
      <div className="row gap" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={!packages.length && !stacks.length} onClick={start}>Install</button>
      </div>
    </Modal>
  )
}
