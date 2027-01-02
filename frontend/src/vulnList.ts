import type { Tone } from './components/ui'
import type { VulnFinding, VulnFix, VulnKernel, VulnReport, VulnSeverity } from './types'

/** The vulnerabilities without their looks: what belongs in one row, what comes first, and what is to do about it. */

export const SEV: VulnSeverity[] = ['critical', 'high', 'medium', 'low', 'negligible', 'unknown']
export const rank = (s: VulnSeverity) => SEV.indexOf(s)
export const worst = (fs: VulnFinding[]) => fs.reduce<VulnSeverity>((w, f) => (rank(f.severity) < rank(w) ? f.severity : w), 'unknown')

/** What somebody can do something about comes first, what has no fix last. */
const FIXES: VulnFix[] = ['fixable', 'image-update', 'reboot', 'pending', 'rebuild', 'none']
export const FIX_LABEL: Record<VulnFix, string> = {
  fixable: 'update available', 'image-update': 'newer image available', reboot: 'reboot needed',
  pending: 'fix released, not installable yet', rebuild: 'fixed upstream, image not rebuilt yet', none: 'no fix yet',
}
/** Amber: there is something to do. A hollow ring: nothing but waiting. */
export const FIX_TONE: Record<VulnFix, Tone> = { fixable: 'warn', 'image-update': 'warn', reboot: 'warn', pending: 'off', rebuild: 'off', none: 'off' }
export const byUpdate = (f: VulnFinding) => f.fix === 'fixable' || f.fix === 'image-update'

/** The four columns of numbers; the last one takes everything below medium together. */
export type Counts = { critical: number; high: number; medium: number; lower: number; lowerText: string }
export function counts(fs: VulnFinding[]): Counts {
  const n = (s: VulnSeverity) => fs.filter((f) => f.severity === s).length
  const rest = SEV.slice(3).map((s) => [n(s), s] as const).filter(([x]) => x)
  return { critical: n('critical'), high: n('high'), medium: n('medium'), lower: rest.reduce((a, [x]) => a + x, 0), lowerText: rest.map(([x, s]) => `${x} ${s}`).join(', ') }
}

/** The fix states of these findings with their number, what can be done first. */
export const fixes = (fs: VulnFinding[]) => FIXES.map((fix) => ({ fix, n: fs.filter((f) => f.fix === fix).length })).filter((x) => x.n)

/** The worst first, and among equals the ones that can be fixed. */
export const sorted = (fs: VulnFinding[]) => [...fs].sort((a, b) => rank(a.severity) - rank(b.severity) || FIXES.indexOf(a.fix) - FIXES.indexOf(b.fix) || (b.score ?? 0) - (a.score ?? 0))

const signature = (fs: VulnFinding[]) => fs.map((f) => `${f.id}:${f.severity}:${f.fix}`).sort().join(' ')

function grouped<T>(items: T[], key: (x: T) => string): T[][] {
  const out = new Map<string, T[]>()
  for (const x of items) {
    const k = key(x), have = out.get(k)
    if (have) have.push(x)
    else out.set(k, [x])
  }
  return [...out.values()]
}

// --- the kernel ---

export type KernelTodo = { tone: Tone; label: string; note: string }
export type KernelGroup = { key: string; machines: string[]; os: string; kernel: VulnKernel; findings: VulnFinding[]; todo: KernelTodo; urgency: number }

function kernelTodo(k: VulnKernel, fs: VulnFinding[]): [number, KernelTodo] {
  const n = Object.fromEntries(fixes(fs).map((x) => [x.fix, x.n])) as Partial<Record<VulnFix, number>>
  const closes = (x?: number) => (x ? `, fixes ${x}` : '')
  if (k.reboot) return [0, { tone: 'warn', label: FIX_LABEL.reboot, note: `Kernel ${k.newest} is installed${closes(n.reboot)}` }]
  if (n.fixable) return [1, { tone: 'warn', label: FIX_LABEL.fixable, note: `Kernel ${k.candidate}${closes(n.fixable)}, then a reboot` }]
  // an older report does not say whether it knew the kernel: nothing found is no good news there
  if (!(k.assessed ?? fs.length > 0)) return [3, { tone: 'off', label: 'not assessed', note: k.assessed === false ? 'This kernel is not a package of the distribution' : 'Check for updates again' }]
  if (!fs.length) return [4, { tone: 'ok', label: 'no known vulnerabilities', note: '' }]
  if (n.pending) return [2, { tone: 'off', label: FIX_LABEL.pending, note: n.none ? `${n.pending} of ${fs.length}, the others have no fix yet` : '' }]
  return [2, { tone: 'off', label: FIX_LABEL.none, note: '' }]
}

/** One row for the machines that run the same kernel with the same result. */
export function kernelGroups(reports: VulnReport[]): KernelGroup[] {
  const rows = reports.filter((r) => r.kernel).map((r) => {
    const kernel = r.kernel!, findings = r.findings.filter((f) => f.kernel)
    return { r, kernel, findings, key: [kernel.running, kernel.version, kernel.newest, kernel.candidate, kernel.reboot, kernel.assessed, kernel.meta.length > 0, r.os, signature(findings)].join('|') }
  })
  return grouped(rows, (x) => x.key).map((g) => {
    const { r, kernel, findings } = g[0], [urgency, todo] = kernelTodo(kernel, findings)
    return { key: g.map((x) => x.r.vm).join('|'), machines: g.map((x) => x.r.vm).sort(), os: r.os, kernel, findings: sorted(findings), todo, urgency }
  }).sort((a, b) => a.urgency - b.urgency || rank(worst(a.findings)) - rank(worst(b.findings)) || b.findings.length - a.findings.length || a.machines[0].localeCompare(b.machines[0]))
}

/** Nothing ever brings this machine a new kernel. */
export const withoutMeta = (k: VulnKernel) => k.assessed !== false && k.meta.length === 0

// --- packages and images ---

export type Found = VulnFinding & { vm: string }
export type PackageGroup = { key: string; machines: string[]; findings: Found[] }

/** One row per package (of an image, or of the machines), for all machines where it is the same version with the same result. */
export function packageGroups(all: Found[]): PackageGroup[] {
  const perMachine = grouped(all, (f) => `${f.vm}|${f.target === 'image' ? f.image : ''}|${f.package}|${f.version}`)
  return grouped(perMachine, (fs) => `${fs[0].target === 'image' ? fs[0].image : ''}|${fs[0].package}|${fs[0].version}|${(fs[0].modules ?? []).join()}|${signature(fs)}`)
    .map((g) => ({ key: `${g[0][0].image ?? ''}|${g[0][0].package}|${g.map((fs) => fs[0].vm).join()}|${g[0][0].version}`, machines: g.map((fs) => fs[0].vm).sort(), findings: sorted(g[0]) as Found[] }))
    .sort((a, b) => {
      const w = worst(a.findings), n = (x: PackageGroup) => x.findings.filter((f) => f.severity === w).length
      return rank(w) - rank(worst(b.findings)) || Number(b.findings.some(byUpdate)) - Number(a.findings.some(byUpdate)) || n(b) - n(a) || a.findings[0].package.localeCompare(b.findings[0].package)
    })
}

/** Machines whose last scan failed, those with the same message together. */
export const scanErrors = (reports: VulnReport[]) =>
  grouped(reports.filter((r) => r.error), (r) => `${r.error}|${!!r.error_at}`).map((g) => ({ machines: g.map((r) => r.vm), error: g[0].error!, at: g[0].error_at ?? null }))
