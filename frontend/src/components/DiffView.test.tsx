import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { diffRows, splitDiff, textRows, type DiffRow } from '../textDiff'
import DiffView from './DiffView'
import FieldDiff from './FieldDiff'
import PlanTable from './PlanTable'

let root: Root
let box: HTMLElement
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })
const show = (ui: ReactNode) => act(async () => root.render(ui))
const line = (r: DiffRow) => ('pieces' in r ? `${r.n ?? ''}${{ add: '+', del: '-', same: ' ' }[r.kind]}${r.pieces.map((p) => (p.hit ? `[${p.text}]` : p.text)).join('')}` : `${r.kind}: ${r.text}`)
const read = (d: string) => diffRows(d).map(line)

describe('a unified diff', () => {
  it('has numbers, says where its parts are and marks only what changed in a line', () => {
    expect(read('--- a/x\n+++ b/x\n@@ -5,3 +5,3 @@ top:\n cores: 4\n-memory_mb: 8192\n+memory_mb: 12288\n disk:\n@@ -18,1 +18,2 @@ ssh_port: 22\n - infra\n+- logs\n')).toEqual([
      'gap: Line 5, after “top:”', '5 cores: 4', '6-memory_mb: [8192]', '6+memory_mb: [12288]', '7 disk:', 'gap: Line 18, after “ssh_port: 22”', '18 - infra', '19+- logs'])
  })
  it('does not take a changed line for the name of a file', () => {
    expect(read('--- a\n+++ b\n@@ -1,2 +1,2 @@\n--- old comment\n+++ new\n same')).toEqual(['1--- old comment', '1+++ new', '2 same'])
  })
  it('leaves a line that is another one without marks, and finds the one that replaces it', () => {
    expect(read('@@ -1,1 +1,2 @@\n-port: 80\n+# added above\n+port: 81')).toEqual(['1-port: [80]', '1+# added above', '2+port: [81]'])
    expect(read('@@ -1,1 +1,1 @@\n-alpha beta\n+gamma: delta')).toEqual(['1-alpha beta', '1+gamma: delta'])
  })
  it('reads a new file, a cut one, a note and what is no diff', () => {
    expect(read('--- /dev/null\n+++ b/x\n@@ -0,0 +1,2 @@\n+a\n+b\n\\ No newline at end of file')).toEqual(['1+a', '2+b', 'note: No newline at end of file'])
    expect(read('@@ -1,90 +1,90 @@\n a\n-b')).toEqual(['1 a', '2-b'])
    expect(read('(binary file)\n')).toEqual(['note: (binary file)'])
    expect(read('')).toEqual([])
  })
  it('names the files when there are several', () => {
    expect(read('--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n--- a/y\n+++ b/y\n@@ -1 +1 @@\n-c\n+d')).toEqual(['file: x', '1-a', '1+b', 'file: y', '1-c', '1+d'])
  })
  it('a masked value stays masked', () => expect(read('@@ -1 +1 @@\n-password: ***\n+password: *** # new')).toEqual(['1-password: ***', '1+password: ***[ # new]']))
  it('is apart from the words before it', () => {
    expect(splitDiff('content differs; mode 644 → 600\n--- current\n+++ desired\n@@ -1 +1 @@\n-a\n+b')).toEqual(['content differs; mode 644 → 600', '--- current\n+++ desired\n@@ -1 +1 @@\n-a\n+b'])
    expect(splitDiff('no diff\n--- here')).toEqual(['no diff\n--- here', ''])
    expect(splitDiff(undefined)).toEqual(['', ''])
  })
  it('is quick with very long lines', () => {
    const l = 'a b '.repeat(20000)
    expect(diffRows(`@@ -1 +1 @@\n-${l}\n+${l}c`).length).toBe(2)
  })
  it('compares two texts as a whole', () => expect(textRows('a\nb 1\nc', 'a\nb 2\nc').map(line)).toEqual([' a', '-b [1]', '+b [2]', ' c']))
})

describe('on the page', () => {
  it('has a sign and a word per line, and says what the sides are', async () => {
    await show(<DiffView diff={'@@ -1 +1 @@\n-a 1\n+a 2'} legend={['now', 'wanted']} />)
    expect([...box.querySelectorAll('.df-row')].map((r) => [r.textContent, r.querySelector('.df-sign')!.getAttribute('aria-label')])).toEqual([['-a 1', 'removed'], ['+a 2', 'added']])
    expect(box.querySelector('.df-legend')!.textContent).toBe('− now+ wanted')
  })
  it('folds a long stretch that did not change', async () => {
    await show(<DiffView diff={`@@ -1,22 +1,22 @@\n-a\n+b\n${Array.from({ length: 20 }, (_, i) => ` line ${i}`).join('\n')}\n-c\n+d`} />)
    expect(box.querySelectorAll('.df-row').length).toBe(4 + 6)
    const fold = box.querySelector<HTMLButtonElement>('.df-fold')!
    expect(fold.textContent).toContain('14 unchanged lines')
    await act(async () => fold.click())
    expect(box.querySelectorAll('.df-row').length).toBe(24)
    expect(fold.getAttribute('aria-expanded')).toBe('true')
  })
  it('a setting: old and new, entries with their sign, a long text as a diff', async () => {
    await show(<><FieldDiff field="memory_mb" from={2048} to={8192} /><FieldDiff field="tags" from={['a']} to={['b']} /><FieldDiff field="description" from={'x\ny'} to={'x\nz'} /></>)
    expect(box.querySelector('strong')!.textContent).toBe('8 GB')
    expect([...box.querySelectorAll('.fd-entry')].map((e) => e.textContent)).toEqual(['− removed a', '+ added b'])
    expect(box.querySelectorAll('.df-row').length).toBe(3)
  })
  it('the plan: words, the raw name in the tooltip, a replace still in red with its note', async () => {
    const c = { vm: 'web01', vmid: 100, destructive: true, note: 'data on its disk is lost' }
    await show(<PlanTable changes={[{ ...c, kind: 'replace', field: 'storage', spec_field: 'storage', current: 'local', desired: 'fast' }, { ...c, kind: 'create', field: null, spec_field: null, current: null, desired: null }]} />)
    const [first, second] = [...box.querySelectorAll('tbody tr')].map((r) => [...r.children])
    expect(first[0].querySelector('.badge')!.className).toContain('bad')
    expect(first[2].querySelector('[title="storage"]')!.textContent).toBe('Storage')
    expect(first[3].textContent).toBe('local → becomes fast')
    expect(first[4].textContent).toBe('data on its disk is lost')
    expect([second[2].textContent, second[3].textContent]).toEqual(['', ''])
  })
})
