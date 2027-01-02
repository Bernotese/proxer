import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { VulnFinding, VulnKernel, VulnReport } from '../types'
import { counts, kernelGroups, packageGroups, scanErrors } from '../vulnList'
import Vulnerabilities from './Vulns'

vi.mock('../me', () => ({ useRole: () => ({ canWrite: true, can: () => true, admin: true }) }))

const find = (id: string, x: Partial<VulnFinding> = {}): VulnFinding => ({
  id, cve: id, severity: 'high', score: 7, summary: 's', package: 'openssl', binaries: ['openssl'], version: '1', fixed: null, candidate: null, fix: 'none', target: 'host', ...x,
})
const kernel = (x: Partial<VulnKernel> = {}): VulnKernel => ({ running: '6.8.0-163-generic', version: '1', installed: ['1'], newest: '1', candidate: null, meta: ['linux-image-generic'], reboot: false, assessed: true, ...x })
const report = (vm: string, findings: VulnFinding[] = [], k: VulnKernel | null = null, x: Partial<VulnReport> = {}): VulnReport =>
  ({ vm, checked: 1, error: null, os: 'Debian GNU/Linux 13', ecosystem: 'Debian:13', packages_scanned: 1, findings, images: [], kernel: k, ...x })
const inKernel = (id: string, x: Partial<VulnFinding> = {}) => find(id, { kernel: '6.8.0-163-generic', package: 'linux', ...x })

describe('what shares a row', () => {
  it('puts machines with the same kernel and the same result together, and what needs a hand first', () => {
    const same = () => [inKernel('CVE-1'), inKernel('CVE-2', { severity: 'low' })]
    const g = kernelGroups([report('b', same(), kernel()), report('a', same().reverse(), kernel()), report('c', [inKernel('CVE-1')], kernel()),
      report('d', [inKernel('CVE-9', { fix: 'reboot' })], kernel({ reboot: true, newest: '2' }))])
    expect(g.map((x) => x.machines)).toEqual([['d'], ['a', 'b'], ['c']])
    expect(g[0].todo).toMatchObject({ tone: 'warn', label: 'reboot needed', note: 'Kernel 2 is installed, fixes 1' })
    expect(g[1].todo.label).toBe('no fix yet')
  })

  it('gives no green light to a kernel nobody compared, or one that waits for a reboot', () => {
    const todo = (k: VulnKernel) => kernelGroups([report('a', [], k)])[0].todo
    expect(todo(kernel()).tone).toBe('ok')
    expect(todo(kernel({ assessed: false }))).toMatchObject({ tone: 'off', label: 'not assessed' })
    expect(todo(kernel({ assessed: undefined }))).toMatchObject({ tone: 'off', note: 'Check for updates again' })
    expect(todo(kernel({ reboot: true, newest: '2' })).label).toBe('reboot needed')
  })

  it('puts the same package with the same findings together, the fixable before the others', () => {
    const at = (vm: string, ...fs: VulnFinding[]) => fs.map((f) => ({ ...f, vm }))
    const g = packageGroups([...at('b', find('CVE-1')), ...at('a', find('CVE-1')), ...at('c', find('CVE-1', { version: '2' })),
      ...at('a', find('CVE-5', { package: 'zlib', fix: 'fixable' })), ...at('a', find('CVE-1', { target: 'image', image: 'x:1' }))])
    expect(g.map((x) => [x.findings[0].package, x.machines.join()])).toEqual([['zlib', 'a'], ['openssl', 'a,b'], ['openssl', 'c'], ['openssl', 'a']])
  })

  it('counts everything below medium together and failures with the same reason once', () => {
    expect(counts([find('1'), find('2', { severity: 'low' }), find('3', { severity: 'unknown' })])).toMatchObject({ critical: 0, high: 1, lower: 2, lowerText: '1 low, 1 unknown' })
    expect(scanErrors([report('a', [], null, { error: 'unreachable' }), report('b', [], null, { error: 'unreachable' })])).toEqual([{ machines: ['a', 'b'], error: 'unreachable', at: null }])
  })
})

describe('the page', () => {
  let box: HTMLElement, root: Root
  beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); box = document.createElement('div'); document.body.append(box); root = createRoot(box) })
  afterEach(() => { act(() => root.unmount()); box.remove(); vi.unstubAllGlobals() })

  it('offers the reboot where a newer kernel waits, and opens the advisories on a click', () => {
    const k = kernel({ reboot: true, newest: '2', meta: [] }), reboot = vi.fn()
    const reports = Object.fromEntries(['pbs', 'router'].map((n) => [n, report(n, [inKernel('CVE-7', { fix: 'reboot', fixed: '2' })], k)]))
    act(() => root.render(<Vulnerabilities reports={reports} busy={false} onStarted={() => {}} rebooter={(n) => (n === 'pbs' ? () => reboot(n) : undefined)} />))
    expect(box.textContent).toContain('No kernel meta package')
    const buttons = [...box.querySelectorAll('button')].filter((b) => b.textContent!.startsWith('Reboot'))
    expect(buttons.map((b) => b.textContent)).toEqual(['Reboot pbs…'])
    act(() => buttons[0].click())
    expect(reboot).toHaveBeenCalledWith('pbs')
    expect(box.textContent).not.toContain('CVE-7')
    act(() => box.querySelector<HTMLElement>('[aria-label^="Show details for kernel"]')!.click())
    expect(box.textContent).toContain('CVE-7')
  })
})
