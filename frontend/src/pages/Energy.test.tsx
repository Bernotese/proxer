import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { forget } from '../answers'
import { MeContext } from '../me'
import type { EnergyMeter, EnergyReport, Me } from '../types'
import Energy from './Energy'
import EnergyDevices from './EnergyDevices'

const api = vi.hoisted(() => ({ energy: vi.fn(), energyHistory: vi.fn(), energyConfig: vi.fn(), saveEnergyConfig: vi.fn(), energySensors: vi.fn(), integrations: vi.fn(), nodes: vi.fn(), machines: vi.fn(), needs: vi.fn() }))
vi.mock('../api', () => ({ api }))

const sum = (kwh: number | null, cost: number | null = null, more = {}) => ({ kwh, cost, missing: 0, since: null, ...more })
const meter = (id: string, more: Partial<EnergyMeter> = {}): EnergyMeter => ({
  id, name: id, connection: 'ha', measures: { kind: 'other', id: '', gone: false }, watts: 80, at: 1, problem: null, calculated: false, history_problem: null, until: 1,
  today: sum(1, 0.3), month: sum(20, 6), year: sum(200, 60), ...more,
})
const total = { ...sum(1, 0.3), measured: 1, calculated: false }
const report = (meters: EnergyMeter[], more: Partial<EnergyReport> = {}): EnergyReport => ({
  price: 0.3, currency: 'EUR', error: null, checked: 1, meters, total: { watts: 80, measured: 1, today: total, month: total, year: total }, connections: [{ id: 'ha', name: 'Home', error: null, history_error: null }], ...more,
})
const ha = { id: 'ha', name: 'Home', capabilities: ['energy'] }

let root: Root, box: HTMLElement
const show = async (page: ReactNode, role = 'admin') => {
  const me = { kind: 'user', name: 'x', role, scope: role === 'viewer' ? 'read' : role, admin: role === 'admin' } as Me
  await act(async () => root.render(<MeContext.Provider value={me}>{page}</MeContext.Provider>))
}
const button = (text: string) => [...box.querySelectorAll('button')].find((b) => b.textContent!.includes(text) || b.getAttribute('aria-label')?.includes(text))!
const change = async (el: HTMLElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(el.constructor.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
})

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  forget()
  for (const f of Object.values(api)) f.mockReset()
  api.needs.mockResolvedValue({ features: [] }); api.nodes.mockResolvedValue({ nodes: [{ node: 'pve' }] }); api.machines.mockResolvedValue([])
  api.integrations.mockResolvedValue({ integrations: [ha], broken: {} })
  api.energyHistory.mockResolvedValue({ error: null, period: 'day', connections: [], bars: [{ key: '2026-12-30', kwh: { a: 2, b: null }, running: false }, { key: '2026-12-31', kwh: { a: null, b: null }, running: true }] })
  box = document.body.appendChild(document.createElement('div')); root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

it('leads to Home Assistant first, then to the plugs', async () => {
  api.energy.mockResolvedValue(report([]))
  api.integrations.mockResolvedValue({ integrations: [], broken: {} })
  await show(<Energy />)
  expect(box.textContent).toContain('Home Assistant is not connected')
  expect(button('Connect Home Assistant')).toBeTruthy()
  await act(async () => root.unmount())
  root = createRoot(box)
  api.integrations.mockResolvedValue({ integrations: [ha], broken: {} })
  await show(<Energy />, 'viewer')
  expect(box.textContent).toContain('No plug is assigned yet')
  expect(button('Assign the plugs')).toBeUndefined()
})

it('never shows what is not known as zero, and says what is calculated or missing', async () => {
  api.energy.mockResolvedValue(report([meter('a', { calculated: true, month: sum(20, 6, { missing: 3 }) }), meter('b', { watts: null, problem: 'its plug is away', today: sum(null), month: sum(null), year: sum(null) })]))
  await show(<Energy />)
  const [a, b] = [...box.querySelectorAll('.en-table tbody tr')].map((r) => r.textContent!)
  expect(a).toContain('calculated from the power'); expect(a).toContain('3 hours missing')
  expect(b).toContain('not known'); expect(b).toContain('its plug is away'); expect(b.match(/not measured/g)).toHaveLength(3)
  expect(b).not.toMatch(/\b0/)
  expect(box.querySelector('.en-sums')!.textContent).toContain('1 of 2 devices')
  // the day nobody measured has no bar, and the keys reach every bar
  expect(box.querySelectorAll('.en-slot .en-bar')).toHaveLength(1)
  await act(async () => box.querySelector('.en-plot')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })))
  expect(box.querySelector('.en-tip')!.textContent).toContain('Nothing was measured')
})

it('says when the source does not answer, and that the sums are older', async () => {
  api.energy.mockResolvedValue(report([meter('a', { watts: null })], { connections: [{ id: 'ha', name: 'Home', error: 'cannot reach it', history_error: null }] }))
  await show(<Energy />)
  const alert = box.querySelector('[role=alert]')!
  expect(alert.textContent).toContain('cannot reach it'); expect(alert.textContent).toContain('from before')
  expect(alert.querySelector('a')!.getAttribute('href')).toBe('#/integrations/ha')
})

it('assigns a plug: the energy sensor follows the power, and the id comes from the device', async () => {
  api.energyConfig.mockResolvedValue({ config: { price: null, currency: 'EUR', meters: [] }, error: null })
  api.energySensors.mockResolvedValue({ id: 'ha', sensors: [{ entity: 'sensor.s_power', name: 'S power', kind: 'power', unit: 'kW', value: 0.08, history: true }, { entity: 'sensor.s_energy', name: 'S energy', kind: 'energy', unit: 'kWh', value: 5, history: true }] })
  api.saveEnergyConfig.mockImplementation(async (config) => ({ config, error: null }))
  await show(<EnergyDevices />)
  await change(box.querySelector('input[type=number]')!, '0.32')
  await act(async () => button('Add a plug').click())
  expect((button('Save') as HTMLButtonElement).disabled).toBe(true)
  const selects = () => box.querySelectorAll<HTMLSelectElement>('.en-plug select')
  expect(selects()[1].textContent).toMatch(/S power \(0.08 kW\)/)
  await change(selects()[0], 'node:pve')
  await change(selects()[1], 'sensor.s_power')
  expect(selects()[2].value).toBe('sensor.s_energy')
  await act(async () => button('Save').click())
  expect(api.saveEnergyConfig).toHaveBeenCalledWith({ price: 0.32, currency: 'EUR', meters: [{ id: 'pve', name: '', connection: 'ha', power: 'sensor.s_power', energy: 'sensor.s_energy', measures: { kind: 'node', id: 'pve' } }] })
  expect(box.textContent).toContain('Saved.')
})

it('keeps a sensor that is gone, and is read-only for a viewer', async () => {
  api.energyConfig.mockResolvedValue({ config: { price: 0.3, currency: 'EUR', meters: [{ id: 'x', name: 'Old', connection: 'ha', power: 'sensor.gone', energy: null, measures: { kind: 'other', id: '' } }] }, error: null })
  api.energySensors.mockResolvedValue({ id: 'ha', sensors: [] })
  await show(<EnergyDevices />, 'viewer')
  expect(box.querySelectorAll<HTMLSelectElement>('.en-plug select')[1].value).toBe('sensor.gone')
  expect(box.textContent).toContain('no such sensor any more')
  expect(box.querySelector('fieldset')!.disabled).toBe(true)
  expect(button('Save')).toBeUndefined()
})
