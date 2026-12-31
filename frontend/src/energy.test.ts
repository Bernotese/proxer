import { expect, it } from 'vitest'
import { barLabel, barName, barsOf, byUse, lacks, measuredOf, measuredValue, meterId, partnerOf, ticksOf } from './energy'
import type { EnergyMeter, EnergyMeterSpec, EnergySensor } from './types'

const sensor = (entity: string, kind: EnergySensor['kind']): EnergySensor => ({ entity, name: entity, kind, unit: kind === 'power' ? 'W' : 'kWh', value: 1, history: true })

it('adds up a bar from what was measured, and nothing measured is not zero', () => {
  const bars = barsOf([{ key: '2026-12-30', kwh: { a: 1, b: null }, running: false }, { key: '2026-12-31', kwh: { a: null, b: null }, running: true }, { key: '2027-01-01', kwh: { a: 0 }, running: false }], ['a', 'b'])
  expect(bars.map((b) => [b.kwh, b.measured])).toEqual([[1, 1], [null, 0], [0, 1]])
  expect(barsOf([{ key: 'x', kwh: { a: 1, b: 2 }, running: false }], ['b'])[0].kwh).toBe(2)
})

it('has round lines on the axis that hold the highest bar', () => {
  for (const max of [0.268, 5.75, 6, 167, 0.004, 1234]) {
    const t = ticksOf(max)
    expect(t[0]).toBe(0)
    expect(t[t.length - 1]).toBeGreaterThanOrEqual(max)
    expect(t[t.length - 2]).toBeLessThan(max)
    expect(t.length).toBeLessThanOrEqual(5)
  }
  expect(ticksOf(5.75)).toEqual([0, 2, 4, 6])
  expect(ticksOf(0)).toEqual([0, 1])
})

it('names a bar in the time of the source, not of the browser', () => {
  expect(barName('2026-12-31T23')).toMatch(/31.*23:00 to 24:00/)
  expect(barName('2026-12-01')).toMatch(/1/)
  expect(barName('2026-12')).toMatch(/2026/)
  expect(barLabel('2026-12-31T06', 0, 48)).toEqual({ text: '06:00', minor: true })
  expect(barLabel('2026-12-31T07', 0, 48)).toBeNull()
  expect(barLabel('2026-12-31', 30, 31)?.minor).toBe(false)
})

it('finds the other sensor of a plug only when it is certain', () => {
  const all = [sensor('sensor.nas_plug_power', 'power'), sensor('sensor.nas_plug_energy', 'energy'), sensor('sensor.desk_energy', 'energy')]
  expect(partnerOf('sensor.nas_plug_power', 'energy', all, new Set())).toBe('sensor.nas_plug_energy')
  expect(partnerOf('sensor.nas_plug_energy', 'power', all, new Set())).toBe('sensor.nas_plug_power')
  expect(partnerOf('sensor.nas_plug_power', 'energy', all, new Set(['sensor.nas_plug_energy']))).toBeNull()
  expect(partnerOf('sensor.nas_plug_power', 'energy', [...all, sensor('sensor.nas_plug_total_energy', 'energy')], new Set())).toBeNull()
  expect(partnerOf('sensor.switch_power', 'energy', all, new Set())).toBeNull()
})

it('makes ids, and says what a row still needs', () => {
  const m: EnergyMeterSpec = { id: '', name: 'Büro Tisch', connection: 'ha', power: null, energy: null, measures: { kind: 'other', id: '' } }
  expect(meterId(m, [])).toMatch(/^bu?-?ro-tisch$/)
  expect(meterId({ name: '', measures: { kind: 'node', id: 'pve' } }, ['pve', 'pve-2'])).toBe('pve-3')
  expect(meterId({ name: '!!', measures: { kind: 'other', id: '' } }, [])).toBe('plug')
  expect(lacks(m)).toMatch(/sensor/)
  expect(lacks({ ...m, name: ' ' })).toMatch(/name/)
  expect(lacks({ ...m, measures: measuredOf('') })).toMatch(/behind/)
  expect(lacks({ ...m, energy: 'sensor.x' })).toBeNull()
  for (const v of ['', 'other:', 'node:pve', 'connection:nas']) expect(measuredValue(measuredOf(v))).toBe(v)
})

it('puts what is not known last', () => {
  const row = (name: string, kwh: number | null) => ({ name, month: { kwh } }) as EnergyMeter
  expect(byUse([row('a', null), row('b', 1), row('c', 0), row('d', 3)]).map((m) => m.name)).toEqual(['d', 'b', 'c', 'a'])
})
