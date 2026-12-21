import { useEffect, useState, type ReactNode } from 'react'
import { api } from '../api'
import { useRole } from '../me'
import { HubModuleDialog } from '../pages/Hub'
import { Led } from './ui'

/**
 * A feature that works through a module says so where it is used: when the module is not in the workspace, this
 * shows a hint and offers its install from the hub, with the usual preview. It shows nothing while the module
 * is there (and while that is not known yet). `children`: what needs the module, as a sentence.
 */
export default function NeedsModule({ id, children, onInstalled }: { id: string; children: ReactNode; onInstalled?: () => void }) {
  const { canWrite, limited } = useRole()
  const [present, setPresent] = useState<boolean | null>(null)
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  useEffect(() => {
    let stale = false
    // GET /api/modules is the list of what is in the workspace; a failed read shows no hint (the page has its own errors)
    api.modules().then((mods) => { if (!stale) setPresent(mods.some((m) => m.id === id)) }).catch(() => {})
    return () => { stale = true }
  }, [id])
  if (note) return <p className="needs-module ok-text" role="status"><Led tone="ok" /><span className="grow">{note}</span></p>
  if (present !== false) return null
  return (
    <div className="needs-module" role="note">
      <Led tone="warn" />
      <span className="grow">{children} The module <code>{id}</code> is not in the workspace yet.</span>
      {canWrite ? <button type="button" className="small" onClick={() => setOpen(true)}>Install from the hub…</button>
        : !limited && <a className="small accent" href="#/modules/~hub">Open the hub</a>}
      {open && <HubModuleDialog id={id} onClose={() => setOpen(false)}
        onDone={(msg) => { setOpen(false); setPresent(true); setNote(msg); onInstalled?.() }} />}
    </div>
  )
}
