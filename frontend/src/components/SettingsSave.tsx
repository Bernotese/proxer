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
