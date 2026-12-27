import type { Tone } from '../components/ui'
import type { HostConnection } from '../types'

/** The connection of a host in the status language: lamp and words. */
export function connectionState(c: HostConnection): { tone: Tone | 'none'; text: string } {
  if (c.ok === false) return { tone: 'bad', text: 'last check failed' }
  if (c.connected) return { tone: 'ok', text: 'connected' }
  return { tone: 'none', text: 'not connected' }
}
