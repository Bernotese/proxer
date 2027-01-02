import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { answerTo, offersChat, QUESTION_MAX } from '../aiMode'
import { api, ApiError } from '../api'
import { useConversation } from '../conversation'
import { askHub } from '../hub'
import { useRole } from '../me'
import { go } from '../router'
import { Icon } from './icons'
import { ErrorBox, useDialogFocus } from './ui'

const PaletteAnswer = lazy(() => import('./PaletteAnswer'))

/** An entry of the search. `also` is further text it is found by (an ID that the label does not show). */
export type PaletteItem = { label: string; hint: string; icon: string; path: string; also?: string }

/** Whether the model was ready when the search was open last, so that fast fingers do not have to wait for the answer. */
let wasReady = false

/** What the model was asked here. `at`: the time of the question in the conversation, null until it is taken; `waits`: another one is answered first. */
export type Asked = { text: string; at: number | null; since: number; waits: boolean }

/** The search entry of an image: it opens that image on the Images page and is found by name and by ID. */
const imageItem = (img: { id: string; name?: string | null }): PaletteItem => ({
  label: img.name || img.id, hint: img.name && img.name !== img.id ? `Image · ${img.id}` : 'Image', icon: 'image',
  path: `/images/${encodeURIComponent(img.id)}`, also: img.id,
})

/**
 * Ctrl/Cmd+K quick jump: pages and what is inside them, apps, machines, hosts, images, modules, jobs, connections and secrets. Mount it only while open; it loads its lists then.
 * With `ai` (the AI mode is on) what was typed can go to the model instead: only when that entry is chosen, never while typing. The
 * answer and its cards are shown here, and they are part of the conversation on the page Chat.
 * A dialog like <Modal>: Tab stays in the search field, Escape closes it and the focus goes back to where it was.
 */
export default function CommandPalette({ pages, ai = false, onClose }: { pages: PaletteItem[]; ai?: boolean; onClose: () => void }) {
  const { limited, writes } = useRole()
  const [q, setQ] = useState('')
  const [sel, setSel] = useState<number | null>(null)  // null: nobody has moved yet
  const [extra, setExtra] = useState<PaletteItem[] | null>(null)
  const box = useRef<HTMLDivElement>(null), field = useRef<HTMLInputElement>(null)
  useDialogFocus(box, onClose)

  useEffect(() => {
    Promise.allSettled([api.vms(), api.hosts(), api.images(), api.modules(), api.apps(), api.jobDefs(), api.integrations(), api.secrets()]).then(([v, h, i, m, a, j, c, s]) => {
      const items: PaletteItem[] = []
      if (a.status === 'fulfilled') a.value.apps.forEach((x) => items.push({ label: x.name, hint: 'App', icon: 'grid', path: `/apps/${x.app.id}`, also: `${x.app.id} ${x.app.address.name}` }))
      if (v.status === 'fulfilled') v.value.forEach(({ vm }) => items.push({ label: vm.name, hint: 'Machine', icon: 'server', path: `/vms/${vm.name}` }))
      if (h.status === 'fulfilled') h.value.hosts.forEach(({ host }) => items.push({ label: host.name, hint: 'Host', icon: 'host', path: `/hosts/${host.name}` }))
      if (i.status === 'fulfilled') i.value.images.forEach((img) => items.push(imageItem(img)))
      if (m.status === 'fulfilled') m.value.forEach((mod) => items.push({ label: mod.name, hint: 'Module', icon: 'modules', path: `/modules/${mod.id}` }))
      if (j.status === 'fulfilled') j.value.jobs.forEach(({ job }) => items.push({ label: job.name || job.id, hint: 'Job', icon: 'jobs', path: `/jobs/def/${encodeURIComponent(job.id)}`, also: `${job.id} ${job.description ?? ''}` }))
      if (c.status === 'fulfilled') c.value.integrations.forEach((x) => items.push({ label: x.name || x.id, hint: `Connection · ${x.label}`, icon: 'plug', path: `/integrations/${encodeURIComponent(x.id)}`, also: x.id }))
      if (s.status === 'fulfilled') s.value.forEach((x) => items.push({ label: x.name, hint: 'Secret', icon: 'key', path: `/secrets/${x.name}`, also: x.description }))
      setExtra(items)
    })
  }, [])

  const results = useMemo(() => {
    const all = [...pages, ...extra ?? []]
    const s = q.trim().toLowerCase()
    if (!s) return all.slice(0, 40)
    // every word has to be somewhere in the entry; a hit in the label comes before one in the other words
    const words = s.split(/\s+/)
    const hits = all.filter((it) => { const text = `${it.label} ${it.hint} ${it.also ?? ''}`.toLowerCase(); return words.every((w) => text.includes(w)) })
    const inLabel = (it: PaletteItem) => (it.label.toLowerCase().includes(s) ? 0 : 1)
    return hits.sort((x, y) => inLabel(x) - inLabel(y)).slice(0, 40)
  }, [q, pages, extra])

  // --- the model: is it there, and what it said to the question that was asked here
  const [ready, setReady] = useState(wasReady)
  useEffect(() => { if (ai) api.ai().then((a) => setReady(wasReady = a.state === 'ready')).catch(() => {}) }, [ai])
  const talk = useConversation(false)
  const [asked, setAsked] = useState<Asked | null>(null)
  const turn = useRef(0), touched = useRef(false), followed = useRef(false)
  useEffect(() => () => { turn.current++ }, [])  // closed: what was not sent yet is not sent any more
  const offer = ai && ready ? offersChat(q, results.length, extra !== null) : 'no'
  const entries = results.length + (offer === 'no' ? 0 : 1)
  // what nobody moved to is chosen with Enter only when it is a hit, or cannot be meant for anything else
  const at = sel === null ? (results.length || offer === 'first' ? 0 : -1) : Math.min(sel, entries - 1)

  // with a keyboard the next words replace these; on a phone the keys on the screen would cover the answer
  const toField = () => {
    touched.current = false
    if (window.matchMedia?.('(pointer: coarse)').matches) field.current?.blur()
    else { field.current?.focus(); field.current?.select() }
  }
  const ask = async () => {
    const mine = ++turn.current, text = q.trim(), since = Date.now(), first = !followed.current
    talk.setError(null)
    setAsked({ text, at: null, since, waits: false })
    toField()
    try {
      for (;;) {
        try {
          // the first question here knows nothing of the conversation, which is out of sight; the next one follows on this one
          const got = await talk.send(() => api.chatSay(text, first))
          followed.current = true
          if (mine === turn.current) setAsked({ text, at: got.entries.findLast((e) => e.role === 'user')?.at ?? null, since, waits: false })
          void talk.load()
          return
        } catch (e) {
          // one question at a time: the last one, asked in the chat or before this search was closed, comes first
          if (!(e instanceof ApiError && e.status === 409) || !(await api.chat()).busy) throw e
        }
        if (mine !== turn.current) return
        setAsked({ text, at: null, since, waits: true })
        await new Promise((r) => window.setTimeout(r, 1000))
        if (mine !== turn.current) return
      }
    } catch (e) { if (mine === turn.current) { setAsked(null); talk.setError((e as Error).message) } }
  }
  const answer = asked?.at != null && talk.chat ? answerTo(talk.chat, asked.at) : undefined
  const failed = answer === null || answer?.at(-1)?.role === 'error'  // Enter asks once more
  const type = (text: string) => { turn.current++; setQ(text); setSel(null); setAsked(null); talk.setError(null) }

  const pick = (i: number) => {
    const it = results[i]
    if (it) { go(it.path); onClose() } else if (i >= 0 && i < entries) void ask()
  }
  const onKey = (e: React.KeyboardEvent) => {
    if (asked) { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); if (failed) void ask() } return }
    if (e.key === 'ArrowDown') { e.preventDefault(); setSel(Math.min(entries - 1, at + 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setSel(Math.max(0, at - 1)) }
    else if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); pick(at) }
  }

  return (
    <div className="modal-backdrop palette-backdrop" onClick={() => { if (!touched.current) onClose() }}>
      <div ref={box} className="cmdk" role="dialog" aria-modal="true" aria-label="Go to" onClick={(e) => e.stopPropagation()}>
        <div className="cmdk-input">
          <Icon name="search" />
          <input ref={field} value={q} maxLength={QUESTION_MAX} placeholder={ai && ready ? 'Go to a page or machine, or say what to do…' : 'Go to a page, setting, app, machine, job, module…'} aria-label="Search"
            role="combobox" aria-expanded={!asked} aria-controls={asked ? undefined : 'cmdk-list'} aria-activedescendant={!asked && at >= 0 ? `cmdk-${at}` : undefined}
            onChange={(e) => type(e.target.value)} onKeyDown={onKey} />
          {asked ? <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}><Icon name="x" /></button> : <kbd>Esc</kbd>}
        </div>
        {talk.error && !asked && <div className="cmdk-error"><ErrorBox error={talk.error} /></div>}
        {asked ? <div className="cmdk-answer" onInput={() => { touched.current = true }}>
          <Suspense><PaletteAnswer asked={asked} answer={answer} talk={talk} readOnly={!writes} onActed={toField} onClose={onClose} /></Suspense>
        </div> : <ul className="cmdk-list" id="cmdk-list" role="listbox">
          {results.map((it, i) => (
            <li key={`${it.hint}-${it.path}-${it.label}`} id={`cmdk-${i}`} role="option" aria-selected={i === at}
              className={i === at ? 'active' : ''} onMouseEnter={() => setSel(i)} onClick={() => pick(i)}>
              <Icon name={it.icon} /><span className="grow ellipsis">{it.label}</span><span className="muted small">{it.hint}</span>
            </li>
          ))}
          {offer !== 'no' && <li id={`cmdk-${results.length}`} role="option" aria-selected={at === results.length}
            className={at === results.length ? 'cmdk-ask active' : 'cmdk-ask'} onClick={() => void ask()}>
            <Icon name="chat" /><span className="grow ellipsis">Ask the model: “{q.trim()}”</span><span className="muted small">AI mode</span>
          </li>}
          {results.length === 0 && <li className="cmdk-empty muted">Nothing here matches “{q}”.{!limited && <> <button type="button" className="link" onClick={() => { askHub(q.trim()); go('/modules/~hub'); onClose() }}>Search the hub for it</button></>}</li>}
        </ul>}
      </div>
    </div>
  )
}
