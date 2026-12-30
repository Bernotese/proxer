import { useEffect, useState } from 'react'
import { api } from '../api'
import { draftHref, type DraftState } from '../drafts'
import { useRole } from '../me'
import { gb } from '../pages/machineSteps'
import type { AppSpec, Draft, VM } from '../types'
import { ask } from './Confirm'
import { KIND_LOOK, IconTile } from './looks'
import RowMenu from './RowMenu'
import { ErrorBox, Led } from './ui'
import { stampOf } from '../time'

const clock = (t: number) => (Date.now() / 1000 - t < 72000 ? new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : stampOf(t))

/** Beside the title of a form that keeps itself: is it kept, and what has to be typed again. */
export function DraftNote({ draft }: { draft: DraftState }) {
  if (draft.state === 'none') return null
  return (
    <span className="page-facts" role="status">
      {draft.state === 'failed' ? <span className="fact warn-text"><Led tone="warn" />The draft could not be saved</span>
        : <span className="fact"><Led tone={draft.state === 'saving' ? 'busy' : 'none'} />{draft.state === 'saving' ? 'Saving the draft…' : `Draft${draft.updated ? `, saved ${clock(draft.updated)}` : ''}`}</span>}
    </span>
  )
}

/** What the draft that was opened did not keep. */
export function LeftOut({ names }: { names: string[] }) {
  return names.length > 0 && <p className="warn" role="note"><span>A draft keeps no passwords. Type {names.length === 1 ? 'this one' : 'these'} again: {names.join(', ')}</span></p>
}

export const discard = (what: string) => ask(`Discard this draft${what ? ` of ${what}` : ''}? Nothing was created from it yet.`, { action: 'Discard', danger: true })

/** The new machines or apps that were begun and not saved. Nothing is there while there are none. */
export default function Drafts({ kind }: { kind: Draft['kind'] }) {
  const { canWrite } = useRole()
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { if (canWrite) api.drafts().then((r) => setDrafts(r.drafts.filter((d) => d.kind === kind))).catch(() => {}) }, [canWrite, kind])
  if (!canWrite || drafts.length === 0) return null
  const remove = async (d: Draft, name: string) => {
    if (!await discard(name)) return
    setError(null)
    try { await api.deleteDraft(d.id); setDrafts((all) => all.filter((x) => x.id !== d.id)) } catch (e) { setError((e as Error).message) }
  }
  return (
    <section className="mlist" aria-label="Drafts">
      <div className="mlist-head"><h2>Drafts</h2><span>begun and not saved. Nothing exists of {drafts.length === 1 ? 'it' : 'them'} yet</span></div>
      <ErrorBox error={error} />
      <div className="mlist-rows">
        {drafts.map((d) => {
          const app = d.data as Partial<AppSpec>, vm = d.data as Partial<VM>
          const name = String(d.data.name || (kind === 'app' ? app.id : '') || '')
          return (
            <article key={d.id} className="mrow" aria-label={name || 'Draft without a name'}>
              <span className="mrow-kind"><IconTile look={kind === 'app' ? ['grid', 'pink'] : KIND_LOOK[vm.type === 'container' ? 'container' : 'vm']} size={16} /></span>
              <div className="mrow-id"><a className="mrow-label" href={draftHref(d)}>{name || 'Without a name'}</a></div>
              <div className="mrow-status"><span className="mrow-state"><Led tone="none" />Draft</span></div>
              <div className="mrow-net"><span className="sub-line">{kind === 'app' ? app.machine ? `for ${app.machine}` : 'no machine chosen' : vm.cores && vm.memory_mb ? `${vm.cores} vCPU · ${gb(vm.memory_mb)}` : ''}</span></div>
              <div className="mrow-hw"><span className="sub-line">saved {clock(d.updated)}</span></div>
              <div className="mrow-actions"><RowMenu of={name || 'the draft'} entries={[
                { label: 'Go on', icon: 'edit', href: draftHref(d) },
                { label: 'Discard…', icon: 'trash', onPick: () => void remove(d, name) },
              ]} /></div>
            </article>
          )
        })}
      </div>
    </section>
  )
}
