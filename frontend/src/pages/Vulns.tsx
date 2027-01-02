import { Fragment, useMemo, useState } from 'react'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import { Badge, Card, ErrorBox, Led, Modal, type Tone } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import { useRole } from '../me'
import type { VulnFinding, VulnFix, VulnKernel, VulnReport, VulnSeverity } from '../types'
import { stampOf } from '../time'

const SEV: VulnSeverity[] = ['critical', 'high', 'medium', 'low', 'negligible', 'unknown']
const SEV_TONE: Record<VulnSeverity, Tone> = { critical: 'bad', high: 'bad', medium: 'warn', low: 'neutral', negligible: 'off', unknown: 'off' }
const FIX_LABEL: Record<VulnFix, string> = {
  fixable: 'update available', pending: 'fix released, not installable yet', none: 'no fix yet',
  'image-update': 'newer image available', rebuild: 'fixed upstream, image not rebuilt yet',
  reboot: 'fixed kernel installed, reboot needed',
}
const FIX_TONE: Record<VulnFix, Tone> = { fixable: 'ok', 'image-update': 'ok', pending: 'warn', rebuild: 'warn', reboot: 'warn', none: 'off' }
const rank = (s: VulnSeverity) => SEV.indexOf(s)
const worst = (fs: VulnFinding[]) => fs.reduce<VulnSeverity>((w, f) => (rank(f.severity) < rank(w) ? f.severity : w), 'unknown')
const osvLink = (id: string) => `https://osv.dev/vulnerability/${encodeURIComponent(id)}`

export function SevBadge({ s, n }: { s: VulnSeverity; n?: number }) {
  return <Badge tone={SEV_TONE[s]}>{n !== undefined ? `${n} ` : ''}{s}</Badge>
}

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

/** The vulnerability part of the Updates page: totals, proposed updates per machine, every finding. */
export default function Vulnerabilities({ reports, busy, onStarted, rebooter }: {
  reports: Record<string, VulnReport>; busy: boolean; onStarted: () => void
  /** what opens the question before a reboot of this machine; undefined when it cannot be rebooted from here */
  rebooter: (vm: string) => (() => void) | undefined
}) {
  const { can } = useRole()
  const [minSev, setMinSev] = useState<VulnSeverity>('medium')
  const [onlyFix, setOnlyFix] = useState(false)
  const [q, setQ] = useState('')
  const [confirm, setConfirm] = useState<{ vm: string; props: Proposal[] } | null>(null)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [limit, setLimit] = useState(50)
  const list = Object.values(reports)
  // kernel findings have their own card: thousands per machine would bury everything else
  const all = useMemo(() => Object.values(reports).flatMap((r) => r.findings.filter((f) => !f.kernel).map((f) => ({ ...f, vm: r.vm }))), [reports])
  const kernels = list.filter((r) => r.kernel)
  const count = (s: VulnSeverity) => all.filter((f) => f.severity === s).length
  const fixable = all.filter((f) => f.fix === 'fixable' || f.fix === 'image-update').length

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const shown = all.filter((f) => rank(f.severity) <= rank(minSev) && (!onlyFix || f.fix === 'fixable' || f.fix === 'image-update')
      && (!needle || [f.id, f.cve, f.package, f.vm, f.image, f.summary].some((x) => x && x.toLowerCase().includes(needle))))
    const groups = new Map<string, (typeof shown)>()
    for (const f of shown) {
      const k = `${f.vm}|${f.target === 'image' ? f.image : 'host'}|${f.package}`
      groups.set(k, [...(groups.get(k) ?? []), f])
    }
    return [...groups.entries()].sort((a, b) => rank(worst(a[1])) - rank(worst(b[1])) || b[1].length - a[1].length)
  }, [all, minSev, onlyFix, q])

  if (list.length === 0) {
    return (
      <Card title="Known vulnerabilities">
        <p className="muted">No scan yet. <strong>Check all for updates</strong> compares packages and container images with OSV.dev. <DocsLink to="vulnerabilities" /></p>
      </Card>
    )
  }
  return (
    <>
      <Card title="Known vulnerabilities" actions={<span className="muted small">source: <a href="https://osv.dev" target="_blank" rel="noreferrer">OSV.dev</a></span>}>
        <div className="vul-sev">
          {SEV.slice(0, 4).map((s) => (
            <button key={s} className={`vul-sev-tile sev-${s}${minSev === s ? ' sel' : ''}`} onClick={() => setMinSev(s)} title={`Show ${s} and worse`}>
              <span className="upd-tile-value">{count(s)}</span><span className="small">{s}</span>
            </button>
          ))}
          <button className={`vul-sev-tile sev-fix${onlyFix ? ' sel' : ''}`} onClick={() => setOnlyFix((x) => !x)} title="Only what an update fixes now">
            <span className="upd-tile-value">{fixable}</span><span className="small">fixable by an update</span>
          </button>
        </div>
        {list.filter((r) => r.error).map((r) => <div key={r.vm} className="warn small"><strong>{r.vm}</strong>: {r.error}{r.error_at ? ` (scan failed ${stampOf(r.error_at)}; the findings below are from the last good scan)` : ''}</div>)}
      </Card>

      <Card title="Proposed updates" actions={<span className="muted small">nothing is installed until you confirm</span>}>
        <p className="muted small">Each row is an update that closes known vulnerabilities. <DocsLink to="vulnerabilities" /></p>
        {list.every((r) => proposals(r).length === 0) && <p className="muted">No update available that fixes a known vulnerability.</p>}
        {list.map((r) => {
          const props = proposals(r)
          if (!props.length) return null
          return (
            <div key={r.vm} className="vul-vm">
              <div className="row between center vul-vm-head">
                <span><Led tone={rank(worst(props.flatMap((p) => p.findings))) <= 1 ? 'bad' : 'warn'} /> <strong className="mono">{r.vm}</strong> <span className="muted small">{r.os}</span></span>
                {can(r.vm) && <button disabled={busy} onClick={() => setConfirm({ vm: r.vm, props })}><Icon name="up" /> Install {props.length} fix{props.length === 1 ? '' : 'es'}…</button>}
              </div>
              <div className="vul-props">
                {props.map((p) => {
                  const sevs = SEV.map((s) => [s, p.findings.filter((f) => f.severity === s).length] as const).filter(([, n]) => n)
                  return (
                    <div key={p.key} className="vul-prop">
                      <div className="vul-prop-main">
                        <span className="chip">{p.kind === 'apt' ? 'apt' : 'image'}</span>
                        <strong className="mono">{p.title}</strong>
                        <span className="mono small"><span className="muted">{p.from}</span> → <strong>{p.to}</strong></span>
                      </div>
                      <div className="vul-prop-meta">
                        {sevs.map(([s, n]) => <SevBadge key={s} s={s} n={n} />)}
                        <span className="muted small">{p.findings.slice(0, 4).map((f) => f.cve ?? f.id).join(', ')}{p.findings.length > 4 ? ` +${p.findings.length - 4}` : ''}</span>
                        {p.modules.length > 0 && <span className="muted small">· from module {p.modules.join(', ')}</span>}
                        {p.stacks.length > 0 && <span className="muted small">· stack {p.stacks.join(', ')}</span>}
                        {p.kind === 'stack' && p.stacks.length === 0 && <span className="warn-text small">· not in a compose stack: update by hand</span>}
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )
        })}
      </Card>

      {kernels.length > 0 && (
        <Card title="Linux kernel" actions={<span className="muted small">only the running kernel counts</span>}>
          <p className="muted small">Fixed by installing a newer kernel and rebooting into it.</p>
          {kernels.map((r) => <KernelRow key={r.vm} vm={r.vm} kernel={r.kernel!} findings={r.findings.filter((f) => f.kernel)} minSev={minSev} busy={busy} onReboot={rebooter(r.vm)} />)}
        </Card>
      )}

      <Card title={`Findings (${rows.reduce((n, [, fs]) => n + fs.length, 0)})`} actions={
        <div className="row gap center">
          <select value={minSev} onChange={(e) => setMinSev(e.target.value as VulnSeverity)} aria-label="Minimum severity">
            {SEV.map((s) => <option key={s} value={s}>{s === 'unknown' ? 'all' : `${s}+`}</option>)}
          </select>
          <label className="check small"><input type="checkbox" checked={onlyFix} onChange={(e) => setOnlyFix(e.target.checked)} /> fixable only</label>
          <input className="log-filter" aria-label="Filter the vulnerabilities" placeholder="CVE, package, machine…" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      }>
        {rows.length === 0 ? <p className="muted">Nothing matches.</p> : (
          <div className="table-wrap"><table className="table vul-table">
            <thead><tr><th><span className="sr-only">Select or open</span></th><th>Package</th><th>Where</th><th>Installed</th><th>Advisories</th><th>Fix</th></tr></thead>
            <tbody>
              {rows.slice(0, limit).map(([k, fs]) => {
                const f0 = fs[0]
                const isOpen = !!open[k]
                const fixes = [...new Set(fs.map((f) => f.fix))]
                return (
                  <Fragment key={k}>
                    <tr className="click" onClick={() => setOpen((o) => ({ ...o, [k]: !o[k] }))}>
                      <td><Icon name={isOpen ? 'down' : 'right'} size={14} /></td>
                      <td><strong className="mono">{f0.package}</strong>{f0.modules?.length ? <div className="muted small">module {f0.modules.join(', ')}</div> : null}</td>
                      <td className="small"><span className="mono">{f0.vm}</span>{f0.target === 'image' && <div className="muted mono">{f0.image}</div>}</td>
                      <td className="mono small">{f0.version}</td>
                      <td><span className="chips">{SEV.map((s) => [s, fs.filter((f) => f.severity === s).length] as const).filter(([, n]) => n).map(([s, n]) => <SevBadge key={s} s={s} n={n} />)}</span></td>
                      <td>{fixes.map((x) => <Badge key={x} tone={FIX_TONE[x]}>{FIX_LABEL[x]}</Badge>)}</td>
                    </tr>
                    {isOpen && (
                      <tr className="upd-detail"><td /><td colSpan={5}>
                        <table className="table upd-sub">
                          <tbody>
                            {fs.map((f) => (
                              <tr key={f.id}>
                                <td><SevBadge s={f.severity} />{f.score != null && <span className="muted small"> {f.score.toFixed(1)}</span>}</td>
                                <td className="mono small"><a href={osvLink(f.id)} target="_blank" rel="noreferrer">{f.cve ?? f.id}</a></td>
                                <td className="small">{f.summary}</td>
                                <td className="mono small">{f.fixed ? <>fixed in {f.fixed}</> : <span className="muted">no fix</span>}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </td></tr>
                    )}
                  </Fragment>
                )
              })}
            </tbody>
          </table></div>
        )}
        {rows.length > limit && <p className="muted small">Showing the {limit} worst of {rows.length} packages. <button className="link small" onClick={() => setLimit((n) => n + 100)}>Show 100 more</button></p>}
      </Card>
      {confirm && <FixDialog vm={confirm.vm} props={confirm.props} onClose={() => setConfirm(null)} onStarted={onStarted} />}
    </>
  )
}

function KernelRow({ vm, kernel, findings, minSev, busy, onReboot }: { vm: string; kernel: VulnKernel; findings: VulnFinding[]; minSev: VulnSeverity; busy: boolean; onReboot?: () => void }) {
  const [open, setOpen] = useState(false)
  const [limit, setLimit] = useState(30)
  const shown = findings.filter((f) => rank(f.severity) <= rank(minSev))
  const by = (x: VulnFix) => findings.filter((f) => f.fix === x).length
  const fixable = by('fixable'), reboot = by('reboot'), pending = by('pending'), none = by('none')
  return (
    <div className="vul-vm">
      <button className="vul-kernel-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <Icon name={open ? 'down' : 'right'} size={14} />
        <strong className="mono">{vm}</strong>
        <span className="mono small">{kernel.running}</span>
        <span className="chips">{SEV.map((s) => [s, findings.filter((f) => f.severity === s).length] as const).filter(([, n]) => n).map(([s, n]) => <SevBadge key={s} s={s} n={n} />)}</span>
        <span className="grow" />
        {findings.length === 0 && <Badge tone="ok">no known vulnerabilities</Badge>}
        {fixable > 0 && <Badge tone="ok">{fixable} fixed by kernel {kernel.candidate}</Badge>}
        {reboot > 0 && <Badge tone="warn">{reboot} fixed after a reboot</Badge>}
        {pending > 0 && <Badge tone="warn">{pending} fix released, not installable yet</Badge>}
        {none > 0 && <Badge tone="off">{none} no fix yet</Badge>}
      </button>
      {kernel.meta.length === 0 && <div className="warn small vul-kernel-note">No kernel meta package (such as <code>linux-image-generic</code> or <code>linux-image-amd64</code>) is installed, so upgrades bring no new kernel. Install one to get fixes.</div>}
      {kernel.reboot && <div className="warn small vul-kernel-note row gap center between wrap"><span>Kernel {kernel.newest} is installed, but {kernel.version} is still running: reboot the machine.</span>
        {onReboot && <button disabled={busy} aria-label={`Reboot ${vm}…`} onClick={onReboot}><Icon name="reboot" />Reboot…</button>}</div>}
      {open && (
        <div className="vul-kernel-list">
          {shown.length === 0 ? <p className="muted small">Nothing at this severity (the filter of the findings table applies).</p> : (
            <table className="table upd-sub"><tbody>
              {shown.slice(0, limit).map((f) => (
                <tr key={f.id}>
                  <td><SevBadge s={f.severity} />{f.score != null && <span className="muted small"> {f.score.toFixed(1)}</span>}</td>
                  <td className="mono small"><a href={osvLink(f.id)} target="_blank" rel="noreferrer">{f.cve ?? f.id}</a></td>
                  <td className="small">{f.summary}</td>
                  <td className="mono small">{f.fixed ? <>fixed in {f.fixed}</> : <span className="muted">no fix</span>}</td>
                  <td><Badge tone={FIX_TONE[f.fix]}>{FIX_LABEL[f.fix]}</Badge></td>
                </tr>
              ))}
            </tbody></table>
          )}
          {shown.length > limit && <p className="muted small">Showing {limit} of {shown.length}. <button className="link small" onClick={() => setLimit((n) => n + 200)}>Show 200 more</button></p>}
        </div>
      )}
    </div>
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
