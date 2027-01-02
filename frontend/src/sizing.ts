/** The page Optimization without its looks: sizes in words, and the lines of its small charts. */
import { shared, sizes } from './changes'
import type { SizingMachine } from './types'

const GB = 1024 ** 3

/** 6144 -> "6 GB", 1536 -> "1.5 GB", 512 -> "512 MB" */
export const memoryText = (mb: number) => (mb >= 1024 ? `${Number((mb / 1024).toFixed(1))} GB` : `${Math.round(mb)} MB`)
export const coresText = (n: number) => `${Number(n.toFixed(1))} CPU`

/** Two sizes next to each other are written in full: rounded they could look the same. */
const both = (a: number, b: number) => shared(...sizes('MB', [a, b]) as [string, string])

/** What a suggestion changes, each as [what, now, then]. */
export function steps(m: SizingMachine): { what: string; from: string; to: string; more: boolean }[] {
  const s = m.suggested
  return [
    ...(s?.cores ? [{ what: 'CPU', from: String(m.cores), to: String(s.cores), more: s.cores > m.cores }] : []),
    ...(s?.memory_mb ? [{ what: 'Memory', from: both(m.memory_mb, s.memory_mb)[0], to: both(m.memory_mb, s.memory_mb)[1], more: s.memory_mb > m.memory_mb }] : []),
  ]
}

/** What the chosen suggestions free and what they take, as a sentence; '' for none. */
export function sumText(list: SizingMachine[]): string {
  const diff = list.map((m) => ({ mb: (m.suggested?.memory_mb ?? m.memory_mb) - m.memory_mb, cores: (m.suggested?.cores ?? m.cores) - m.cores }))
  const words = (sign: 1 | -1) => {
    const mb = diff.reduce((n, d) => n + Math.max(0, d.mb * sign), 0), cores = diff.reduce((n, d) => n + Math.max(0, d.cores * sign), 0)
    return [mb > 0 && `${memoryText(mb)} of memory`, cores > 0 && `${cores} CPU`].filter(Boolean).join(' and ')
  }
  const less = words(-1), more = words(1)
  return [less && `frees ${less}`, more && `takes ${more} more`].filter(Boolean).join(', and ')
}

/** The values of a chart as 0..1 of what the machine has; null where nothing is known. */
export const shares = (m: SizingMachine, what: 'cpu' | 'memory'): (number | null)[] =>
  m.history.map(([, , high, memory]) => {
    const v = what === 'cpu' ? (high === null ? null : high / m.cores) : memory === null ? null : (memory * GB) / (m.memory_mb * 1024 ** 2)
    return v === null ? null : Math.min(1, v)
  })

/** An SVG path for an area under these values in a box of `w` by `h`. A gap in the values is a gap in it. */
export function area(values: (number | null)[], w: number, h: number): string {
  const step = w / (values.length || 1)
  return values.map((v, i) => (v === null ? '' : `M${(i * step).toFixed(1)} ${h}v${-Math.max(1, v * h).toFixed(1)}h${step.toFixed(1)}V${h}z`)).join('')
}

/** Why there is no suggestion, in a few words. */
export function calmText(m: SizingMachine, minDays: number): string {
  if (m.problem) return 'Proxmox did not give its history'
  if (m.state === 'early') return m.days < minDays ? `${Math.floor(m.days)} of ${minDays} days seen` : `Memory measured for ${Math.floor(m.memory?.days ?? 0)} of ${minDays} days`
  if (m.state === 'unknown') return 'No values yet'
  return m.memory_open ? 'CPU fits, memory not known' : 'Fits'
}
