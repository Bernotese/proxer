import { useEffect, useSyncExternalStore } from 'react'
import { onWrite } from './answers'
import { api } from './api'
import type { Tone } from './components/ui'
import type { AppState as AppStateOut, MachineState, StateId, States } from './types'

/** The states of machines and apps (GET /api/states) in the words and lamps of the UI, the same on every page. */
export const STATE: Record<StateId, { word: string; tone: Tone | 'none'; count: string }> = {
  new: { word: 'Not rolled out', tone: 'none', count: 'not rolled out' },
  incomplete: { word: 'Incomplete', tone: 'bad', count: 'incomplete' },
  changes: { word: 'Changes open', tone: 'warn', count: 'with open changes' },
  restart: { word: 'Reboot needed', tone: 'warn', count: 'to reboot' },
  no_access: { word: 'No access', tone: 'bad', count: 'without access' },
  ready: { word: 'Ready', tone: 'ok', count: 'ready' },
  unmanaged: { word: 'Not handed over', tone: 'off', count: 'not handed over' },
  leftover: { word: 'Only on Proxmox', tone: 'warn', count: 'only on Proxmox' },
}
/** What a run is doing on it right now. */
const DOING: Record<string, string> = {
  apply: 'being rolled out', deploy: 'being rolled out', configure: 'being rolled out', pipeline: 'a job works on it', upgrade: 'being updated', power: 'being switched',
  'app-install': 'being installed', 'app-remove': 'being removed', 'vm-restore': 'being restored', destroy: 'being removed', 'service-user': 'the login is being moved',
}
export const doing = (action: string) => DOING[action] ?? 'a run works on it'

let current: States | null = null
let asked = 0
const listeners = new Set<() => void>()

export function loadStates() {
  const mine = ++asked
  const set = (next: States | null) => {
    if (mine !== asked || JSON.stringify(next) === JSON.stringify(current)) return
    current = next
    for (const l of listeners) l()
  }
  return api.states().then(set).catch(() => set(null))  // unknown is not "ready"
}

const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }
const POLL_MS = 5000

/** The states, kept fresh while a page shows them. null = not known. */
export function useStates(): States | null {
  useEffect(() => {
    void loadStates()
    const off = onWrite(() => { void loadStates() })
    const timer = window.setInterval(() => { if (!document.hidden) void loadStates() }, POLL_MS)
    return () => { off(); window.clearInterval(timer) }
  }, [])
  return useSyncExternalStore(subscribe, () => current)
}

export const machineState = (all: States | null, name: string): MachineState | undefined => all?.machines.find((m) => m.name === name)
export const appStateOf = (all: States | null, id: string): AppStateOut | undefined => all?.apps.find((a) => a.id === id)

/** Lamp and word: the state, or what a run is doing there right now. A machine that waits for a reboot is ready; the reboot is a task (todo.ts). */
export function stateLook(s: MachineState | AppStateOut): { tone: Tone | 'none'; text: string } {
  const look = STATE[s.state === 'restart' ? 'ready' : s.state]
  return s.busy ? { tone: 'busy', text: doing(s.busy.action) } : { tone: look.tone, text: look.word }
}
