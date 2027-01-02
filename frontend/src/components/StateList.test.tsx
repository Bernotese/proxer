import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useStateList } from '../stateList'
import { FoldRow, StateFacts } from './StateList'

type S = 'ok' | 'bad' | 'off'
type Row = [string, S]

function List({ rows }: { rows: Row[] }) {
  const list = useStateList(rows, (r) => r[1], (s) => s === 'ok')
  return <>
    <StateFacts of="things" filter={list.filter} onFilter={list.setFilter}
      states={(['bad', 'off', 'ok'] as S[]).map((id) => ({ id, tone: 'ok' as const, word: id, n: list.count(id) }))} />
    <table><tbody>
      {list.rows.map((r) => <tr key={r[0]} className="row"><td>{r[0]}</td></tr>)}
      {list.fine.length > 0 && <FoldRow cols={1} open={list.unfolded} onToggle={list.toggle}>{list.fine.length} fine</FoldRow>}
      {list.unfolded && list.fine.map((r) => <tr key={r[0]} className="row"><td>{r[0]}</td></tr>)}
    </tbody></table>
  </>
}

let root: Root, box: HTMLElement
const show = (rows: Row[]) => act(async () => root.render(<List rows={rows} />))
const seen = () => [...box.querySelectorAll('.row')].map((r) => r.textContent)
const fact = (word: string) => [...box.querySelectorAll<HTMLButtonElement>('.fact-switch')].find((b) => b.textContent!.endsWith(word))
const fold = () => box.querySelector<HTMLButtonElement>('.fold-row button')
const click = (b: HTMLElement) => act(async () => b.click())
const ok = (n: number): Row[] => Array.from({ length: n }, (_, i) => [`ok${i}`, 'ok'])

beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); box = document.body.appendChild(document.createElement('div')); root = createRoot(box) })
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('keeps what is open in sight and folds what is fine with its number', async () => {
  await show([...ok(4), ['x', 'bad']])
  expect(seen()).toEqual(['x'])
  expect(fold()!.textContent).toContain('4 fine')
  expect(fold()!.getAttribute('aria-expanded')).toBe('false')
  await click(fold()!)
  expect(seen()).toEqual(['x', 'ok0', 'ok1', 'ok2', 'ok3'])
})

it('folds nothing while nothing is open, or when only few rows are fine', async () => {
  await show(ok(6))
  expect(seen()).toHaveLength(6)
  expect(fold()).toBeNull()
  // one state: a number, nothing to choose
  expect(box.querySelector('.fact-switch')).toBeNull()
  expect(box.textContent).toContain('6 ok')
  await show([...ok(3), ['x', 'bad']])
  expect(seen()).toHaveLength(4)
})

it('shows one state, also the folded one, and a second click takes the filter off', async () => {
  await show([...ok(4), ['x', 'bad'], ['y', 'off']])
  await click(fact('ok')!)
  expect(seen()).toEqual(['ok0', 'ok1', 'ok2', 'ok3'])
  expect(fact('ok')!.getAttribute('aria-pressed')).toBe('true')
  expect(fold()).toBeNull()
  await click(fact('ok')!)
  expect(seen()).toEqual(['x', 'y'])
})

it('ends a filter whose state is gone, so that the list is never empty without a reason', async () => {
  await show([...ok(4), ['x', 'bad'], ['y', 'off']])
  await click(fact('off')!)
  expect(seen()).toEqual(['y'])
  await show([...ok(4), ['x', 'bad']])
  expect(seen()).toEqual(['x'])
})
