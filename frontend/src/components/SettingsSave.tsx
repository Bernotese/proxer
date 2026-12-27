import { useLastSave } from '../saveState'
import type { SettingsDraft } from '../settingsDraft'
import { Icon } from './icons'
import { ReadOnlyNote } from './ui'

/** The button of a page that edits proxer.yaml, or the note that only admins do. */
export function SettingsSave({ draft: { save, saved, dirty, busy, admin, role } }: { draft: SettingsDraft }) {
  const lastSave = useLastSave()
  if (!admin) return <ReadOnlyNote role={role} what="only admins change settings" />
  return (
    <button className="primary" disabled={busy} onClick={save}>
      {busy ? 'Saving…' : saved && lastSave?.pending ? 'Saved locally' : saved ? <><Icon name="check" />Saved</> : dirty ? 'Save & commit •' : 'Save & commit'}
    </button>
  )
}

/**
 * The same, in view wherever the page is scrolled to: shown while something is unsaved or a save was refused, with
 * the reason beside the button. Discard reads the saved settings again.
 */
export function SettingsBar({ draft: { save, discard, dirty, busy, admin, error } }: { draft: SettingsDraft }) {
  if (!admin || !dirty) return null
  return (
    <div className="save-bar" role="region" aria-label="Unsaved changes">
      <strong>Unsaved changes</strong>
      {error ? <span className="bad-text grow" role="alert">{error}</span> : <span className="muted grow">Saving makes one commit in the workspace.</span>}
      <button disabled={busy} onClick={discard}>Discard</button>
      <button className="primary" disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save & commit'}</button>
    </div>
  )
}
