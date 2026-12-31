/** The page Energy without its looks: numbers in words, the bars of the chart, and what the form of the plugs suggests. */
import type { EnergyBar, EnergyMeasured, EnergyMeter, EnergyMeterSpec, EnergySensor, EnergySpan } from './types'

const number = (v: number, digits: number) => v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })
/** "4.52 kWh", "128 kWh": as many digits as say something. */
export const kwhText = (v: number) => `${number(v, v < 10 ? 2 : v < 100 ? 1 : 0)} kWh`
export const wattText = (v: number) => `${number(v, Math.abs(v) < 10 && v % 1 ? 1 : 0)} W`
export function costText(v: number, currency: string): string {
  try { return v.toLocaleString(undefined, { style: 'currency', currency }) } catch { return `${number(v, 2)} ${currency}` }
}

export const SPANS: { id: EnergySpan; label: string; title: string; every: string }[] = [
  { id: 'hour', label: '48 hours', title: 'The last 48 hours', every: 'Hour' },
  { id: 'day', label: '31 days', title: 'The last 31 days', every: 'Day' },
  { id: 'month', label: '12 months', title: 'The last 12 months', every: 'Month' },
]

/** One bar: what the chosen devices used in it. `kwh` null: nothing was measured, which is not zero. */
export type Bar = { key: string; kwh: number | null; running: boolean; parts: { id: string; kwh: number | null }[]; measured: number }
export function barsOf(bars: EnergyBar[], meters: string[]): Bar[] {
  return bars.map((b) => {
    const parts = meters.map((id) => ({ id, kwh: b.kwh[id] ?? null }))
    const there = parts.filter((p) => p.kwh !== null)
    return { key: b.key, running: b.running, parts, measured: there.length, kwh: there.length ? there.reduce((n, p) => n + p.kwh!, 0) : null }
  })
}

/** The lines of the axis: round numbers from zero to just above the highest bar. */
export function ticksOf(max: number): number[] {
  if (!(max > 0)) return [0, 1]
  const rough = max / 3, unit = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 2.5, 5, 10].map((n) => n * unit).find((s) => s * 4 >= max)!
  return Array.from({ length: Math.ceil(max / step - 1e-9) + 1 }, (_, i) => Number((i * step).toPrecision(6)))
}

// the keys are the local time of the source: written as they are, whatever the time zone of the browser is
const parse = (key: string) => {
  const [y, m, d = '1', h = '0'] = key.split(/[-T]/)
  return new Date(Date.UTC(Number(y), Number(m) - 1, Number(d), Number(h)))
}
const text = (d: Date, o: Intl.DateTimeFormatOptions) => d.toLocaleString(undefined, { ...o, timeZone: 'UTC' })
/** What a bar is called where there is room for all of it. */
export function barName(key: string): string {
  const d = parse(key)
  if (key.length === 7) return text(d, { month: 'long', year: 'numeric' })
  const day = text(d, { weekday: 'short', day: 'numeric', month: 'short' })
  if (key.length === 10) return day
  const h = d.getUTCHours(), two = (n: number) => String(n).padStart(2, '0')
  return `${day}, ${two(h)}:00 to ${two(h + 1)}:00`
}
/** What stands under a bar; empty for most of them. `minor`: left out where it is narrow. */
export function barLabel(key: string, index: number, count: number): { text: string; minor: boolean } | null {
  const d = parse(key)
  if (key.length === 7) return { text: text(d, { month: 'short' }), minor: (count - 1 - index) % 2 !== 0 }
  if (key.length === 10) return (count - 1 - index) % 5 ? null : { text: text(d, { day: 'numeric', month: 'short' }), minor: (count - 1 - index) % 10 !== 0 }
  const h = d.getUTCHours()
  if (h % 6) return null
  return { text: h ? `${String(h).padStart(2, '0')}:00` : text(d, { day: 'numeric', month: 'short' }), minor: h !== 0 && h !== 12 }
}

/** Where the device behind a plug has a page. */
export function measuredHref({ kind, id, gone }: EnergyMeter['measures']): string | null {
  if (gone) return null
  return kind === 'connection' ? `#/integrations/${encodeURIComponent(id)}` : kind === 'machine' ? `#/hosts/${encodeURIComponent(id)}` : null
}

/** The device that used the most this month comes first, one that is not known last. */
export const byUse = (rows: EnergyMeter[]) => [...rows].sort((a, b) => (b.month.kwh ?? -1) - (a.month.kwh ?? -1) || a.name.localeCompare(b.name))

// --- the form ---------------------------------------------------------------------------------------------
const STEM = /_(current_)?(power|energy|consumption|wattage|total|total_energy|energy_total|power_consumption|leistung|energie|verbrauch)$/
const stem = (entity: string) => { let s = entity; for (let n = 0; n < 3; n++) s = s.replace(STEM, ''); return s }
/** The other sensor of the same plug: sensor.nas_plug_power and sensor.nas_plug_energy. Only when there is exactly one. */
export function partnerOf(entity: string, kind: EnergySensor['kind'], sensors: EnergySensor[], taken: Set<string>): string | null {
  const same = sensors.filter((s) => s.kind === kind && s.entity !== entity && !taken.has(s.entity) && stem(s.entity) === stem(entity))
  return same.length === 1 ? same[0].entity : null
}
/** An id for a new entry of energy.yaml, from what it measures or its name. */
export function meterId(m: Pick<EnergyMeterSpec, 'name' | 'measures'>, taken: string[]): string {
  const base = (m.measures.id || m.name).toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 34).replace(/-+$/, '') || 'plug'
  for (let n = 1; ; n++) { const id = n > 1 ? `${base}-${n}` : base; if (!taken.includes(id)) return id }
}
/** What is still missing in a row of the form, or null. */
export function lacks(m: EnergyMeterSpec): string | null {
  if (m.measures.kind !== 'other' && !m.measures.id) return 'Choose what is behind the plug.'
  if (m.measures.kind === 'other' && !m.name.trim()) return 'Give it a name.'
  if (!m.power && !m.energy) return 'Choose a sensor.'
  return null
}
/** The value of the choice "what is behind it", and back. */
export const measuredValue = (m: EnergyMeasured) => (m.kind === 'other' ? 'other:' : m.id && `${m.kind}:${m.id}`)
export const measuredOf = (v: string): EnergyMeasured => {
  const at = v.indexOf(':')
  return at < 0 ? { kind: 'node', id: '' } : { kind: v.slice(0, at) as EnergyMeasured['kind'], id: v.slice(at + 1) }
}
