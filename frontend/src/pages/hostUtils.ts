import type { Tone } from '../components/ui'
import type { HostConnection, HostFacts } from '../types'

/** The connection of a host in the status language: lamp and words. */
export function connectionState(c: HostConnection): { tone: Tone | 'none'; text: string } {
  if (c.ok === false) return { tone: 'bad', text: 'last check failed' }
  if (c.connected) return { tone: 'ok', text: 'connected' }
  return { tone: 'none', text: 'not connected' }
}

export const factsLine = (f: HostFacts) =>
  [f.arch, f.model, f.cpus ? `${f.cpus} CPU` : '', f.memory_mb ? `${(f.memory_mb / 1024).toFixed(1)} GB` : ''].filter(Boolean).join(' · ')
