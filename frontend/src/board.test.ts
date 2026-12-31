import { describe, expect, it } from 'vitest'
import { add, closeGaps, faceOf, heading, move, narrow, places, push, reading, resize, rows, TILE } from './board'
import type { Place } from './types'

const at = (id: string, x: number, y: number, w = 3, h = 2): Place => ({ id, x, y, w, h })
const spot = (list: Place[], id: string) => { const p = list.find((x) => x.id === id)!; return [p.x, p.y, p.w, p.h] }
const clear = (list: Place[]) => list.every((a, i) => list.every((b, j) => i >= j || a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y))
const tile = (id: string, group: string) => ({ id, group, hidden: false })
const lab = [at('group:Media', 0, 0, 12, 1), at('a', 0, 1), at('b', 3, 1), at('group:Web', 0, 3, 12, 1), at('c', 0, 4), at('d', 3, 4), at('e', 6, 4)]

describe('the board', () => {
  it('arranges widgets and groups by itself, small groups side by side', () => {
    const list = places({ groups: ['A', 'B', 'C'], widgets: [{ id: 'widget:clock', kind: 'clock' }], tiles: [tile('a', 'A'), tile('b', 'B'), ...['1', '2', '3', '4', '5'].map((n) => tile(n, 'C'))], layout: [] })
    expect([spot(list, 'group:A'), spot(list, 'group:B'), spot(list, 'group:C')]).toEqual([[0, 2, 3, 1], [3, 2, 3, 1], [0, 5, 12, 1]])
    expect(clear(list)).toBe(true)
  })
  it('makes room for what is dropped, and nothing slips over the heading of its group', () => {
    const big = resize(lab, 'a', 4, 4)
    expect(clear(big)).toBe(true)
    const web = big.find((p) => p.id === 'group:Web')!
    expect(['c', 'd', 'e'].map((id) => heading(big, big.find((p) => p.id === id)!)?.id)).toEqual(['group:Web', 'group:Web', 'group:Web'])
    expect(web.y).toBeGreaterThanOrEqual(5)
    expect(spot(move(lab, 'c', 3, 1), 'c')).toEqual([3, 1, 3, 2])
    expect(clear(move(lab, 'c', 3, 1))).toBe(true)
  })
  it('stays inside, and takes the tiles along with their heading', () => {
    expect(spot(move(lab, 'a', -5, -5), 'a')).toEqual([0, 0, 3, 2])
    expect(spot(move(lab, 'b', 30, 1), 'b')).toEqual([9, 1, 3, 2])
    expect(spot(resize(lab, 'b', 99, 1), 'b')).toEqual([3, 1, 9, 1])
    const up = move(lab, 'group:Web', 0, 0)
    expect(['group:Web', 'c', 'group:Media', 'a'].map((id) => spot(up, id)[1])).toEqual([0, 1, 3, 4])
  })
  it('finds a place for what came later under its group, also when a file has two things in one place', () => {
    expect(spot(add(lab, 'f', TILE, 'Media'), 'f')).toEqual([6, 1, 3, 2])
    expect(spot(add(lab, 'f', TILE, 'New'), 'f')[1]).toBe(rows(lab))
    expect(clear(push([at('x', 0, 0), at('y', 0, 0), at('z', 1, 1)], new Set()))).toBe(true)
  })
  it('closes gaps', () => {
    expect(closeGaps([at('a', 0, 4), at('b', 0, 9), at('c', 6, 2)]).map((p) => [p.id, p.y])).toEqual([['c', 0], ['a', 0], ['b', 2]])
  })
  it('keeps the groups together on a phone', () => {
    const small = narrow(lab, 4)
    expect(reading(small).map((p) => p.id)).toEqual(lab.map((p) => p.id))
    expect(clear(small) && small.every((p) => p.x + p.w <= 4)).toBe(true)
  })
  it('draws a tile for the room it has', () => {
    expect([faceOf(280, 1), faceOf(80, 2), faceOf(280, 2), faceOf(200, 4), faceOf(480, 4)]).toEqual(['line', 'icon', 'row', 'stack', 'big'])
  })
})
