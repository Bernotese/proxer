import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import { replaceAddress } from './router'
import type { Draft } from './types'

/** Where a draft is opened again. */
export const draftHref = (d: Pick<Draft, 'id' | 'kind'>) => `#/${d.kind === 'app' ? 'apps' : 'vms'}/draft/${d.id}`

/** Not crypto.randomUUID(): browsers have that only over HTTPS, and Proxer is often reached without. */
export const newDraftId = () => [...crypto.getRandomValues(new Uint8Array(8))].map((b) => b.toString(16).padStart(2, '0')).join('')

export type DraftState = {
  /** saved: what the form holds now is on the server */
  state: 'none' | 'saving' | 'saved' | 'failed'
  updated: number | null
  /** the passwords the draft does not keep */
  leftOut: string[]
  /** Throw the draft away: after a save of the real thing, or because the person says so. */
  drop: () => Promise<void>
}

const WAIT = 600

/**
 * Keeps what a form holds on the server while it is filled in: a moment after the last change, and when the page is left.
 * `active`: the person has typed something. `opened`: the draft the form was opened with. The address of the page becomes
 * that of the draft with the first save, so a reload finds it again.
 */
export function useDraft(kind: Draft['kind'], data: Record<string, unknown> | null, active: boolean, opened?: Draft | null): DraftState {
  const [saved, setSaved] = useState<{ text: string; updated: number; leftOut: string[] } | null>(null)
  const [failed, setFailed] = useState('')
  const [made] = useState(newDraftId)
  const id = opened?.id ?? made
  const text = active && data ? JSON.stringify(data) : ''
  // what has to survive a new render: the save on its way, the text that waits, and that it is over
  const live = useRef({ gone: false, waiting: '', going: Promise.resolve() as Promise<unknown>, there: false, shown: true })

  const put = useRef((_: string) => {})
  useEffect(() => {
    put.current = (body) => {
      const now = live.current
      now.waiting = ''
      // one after the other: an older text must not arrive last
      now.going = now.going.then(async () => {
        if (now.gone) return
        try {
          const d = await api.saveDraft(id, kind, JSON.parse(body))
          now.there = true
          if (!now.shown || now.gone) return
          setSaved({ text: body, updated: d.updated, leftOut: d.left_out }); setFailed('')
          replaceAddress(draftHref({ id, kind }).slice(1))
        } catch { if (now.shown) setFailed(body) }
      })
    }
  })
  useEffect(() => {
    if (!text || live.current.gone) return
    live.current.waiting = text
    const t = window.setTimeout(() => put.current(text), WAIT)
    return () => window.clearTimeout(t)
  }, [text])
  useEffect(() => {
    const now = live.current
    now.shown = true
    return () => { now.shown = false; if (now.waiting && !now.gone) put.current(now.waiting) }
  }, [])

  const drop = async () => {
    const now = live.current
    now.gone = true
    await now.going
    if (now.there || opened) await api.deleteDraft(id).catch(() => {})
  }
  const state = !text ? (opened ? 'saved' : 'none') : saved?.text === text ? 'saved' : failed === text ? 'failed' : 'saving'
  return { state, updated: saved?.updated ?? opened?.updated ?? null, leftOut: saved?.leftOut ?? opened?.left_out ?? [], drop }
}
