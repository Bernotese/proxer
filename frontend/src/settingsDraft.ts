import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import { useRole } from './me'
import { useDirtyGuard } from './router'
import type { Settings } from './types'

/**
 * The settings of Proxer (proxer.yaml) as a form. Several pages edit parts of the one file, so a save sends the changed
 * fields on top of what is stored then: a page that was open for a while does not put back what was saved elsewhere.
 */
export function useSettingsDraft() {
  const { admin, role } = useRole()
  const [s, setS] = useState<Settings | null>(null)
  const [changed, setChanged] = useState<Partial<Settings>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [epoch, setEpoch] = useState(0)  // bumped when the saved settings were read again: for cards that show their status
  const latest = useRef(changed)  // what is changed right now, for an answer that arrives later
  useEffect(() => { latest.current = changed }, [changed])
  const [saved, setSaved] = useState(false)
  const dirty = Object.keys(changed).length > 0
  useDirtyGuard(dirty && admin)
  useEffect(() => { api.settings().then(setS).catch((e) => setError(e.message)) }, [])

  const set = (patch: Partial<Settings>) => {
    setSaved(false)
    setS((cur) => (cur ? { ...cur, ...patch } : cur))
    setChanged((cur) => ({ ...cur, ...patch }))
  }
  const save = async () => {
    setError(null); setBusy(true)
    try {
      setS(await api.saveSettings({ ...await api.settings(), ...changed }))
      setChanged({}); setSaved(true); setEpoch((n) => n + 1)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  /** Back to what is saved. What is typed while the answer is on its way was typed after the click, and stays. */
  const discard = async () => {
    setError(null); setBusy(true)
    const dropped = changed
    try {
      const stored = await api.settings()
      const later = Object.fromEntries(Object.entries(latest.current).filter(([k, v]) => dropped[k as keyof Settings] !== v)) as Partial<Settings>
      setS({ ...stored, ...later }); setChanged(later); setEpoch((n) => n + 1)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return { s, set, save, discard, dirty, changed, saved, busy, error, epoch, admin, role }
}
export type SettingsDraft = ReturnType<typeof useSettingsDraft>

/** Scrolls to the card `s-<section>` an address names (#/settings/runs), once the page has it. */
export function useSection(section: string | undefined, ready = true) {
  useEffect(() => { if (section && ready) openSection(section)?.scrollIntoView?.({ block: 'start' }) }, [section, ready])
}

/** Cards that were split up: an old link still finds its place. */
const MOVED: Record<string, string> = { engine: 'runs', templates: 'resources' }

/** The section to jump to, opened when it is folded. */
export function openSection(id: string) {
  const el = document.getElementById(`s-${MOVED[id] ?? id}`)
  el?.querySelector<HTMLDetailsElement>(':scope > details.card-fold')?.setAttribute('open', '')
  return el
}
