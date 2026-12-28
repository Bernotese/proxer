import { useEffect, useId, useRef, useState } from 'react'
import { Modal } from './ui'

/**
 * The one question before something goes or cannot be taken back. The rule (docs/ui-design.md): a change to a draft
 * asks nothing; what deletes in the workspace or changes something outside asks here, with what still uses it;
 * what loses data on Proxmox has the name typed (`typed`).
 */
export type Question = {
  /** the button that goes on: a verb, as on the button that opened the question */
  action: string
  /** the button is red: something is deleted or lost */
  danger?: boolean
  /** what still refers to it, each on a line */
  usedBy?: string[]
  /** the word to type before the button works: the name of what is lost */
  typed?: string
  /** the heading, where the question does not start with it; the text is then all body */
  title?: string
}
type Pending = Question & { text: string; answer: (yes: boolean) => void }

let host: ((p: Pending) => void) | null = null
let forget: (() => void) | null = null

/**
 * Answers the open question with no. For the shell when the session ends: whoever signs in again decides anew, it may
 * be somebody else by then.
 */
export const forgetQuestion = () => forget?.()

/**
 * Asks and resolves to the answer. `text` is the whole question: its first sentence becomes the heading, lines that
 * start with "- " or "•" a list. Without the dialog layer (a page rendered alone) the browser's own question is asked.
 */
export function ask(text: string, q: Question = { action: 'OK' }): Promise<boolean> {
  if (!host) return Promise.resolve(window.confirm(q.usedBy?.length ? `${text}\n\nStill used by:\n${q.usedBy.map((u) => `- ${u}`).join('\n')}` : text))
  return new Promise((answer) => host!({ ...q, text, answer }))
}

/** The heading and the rest of a question: "Remove web01? It stays on Proxmox." */
export function parts(text: string): { title: string; body: string } {
  // a question mark ends the heading only at the end of a sentence: one inside a value ("a=b?c") does not
  const end = text.search(/\?(?=\s|$)|\n/)
  if (end < 0 || text[end] === '\n') return { title: end < 0 ? text : text.slice(0, end), body: end < 0 ? '' : text.slice(end).trim() }
  return { title: text.slice(0, end + 1), body: text.slice(end + 1).trim() }
}

type Block = { lead: string; items: { text: string; more: string[] }[] }
/** The paragraphs of a question: text, then the lines that start with "- " or "•" as a list; an indented line belongs to the item above it. */
export function blocks(body: string): Block[] {
  return body.split(/\n\n+/).filter(Boolean).map((part) => {
    const out: Block = { lead: '', items: [] }
    for (const line of part.split('\n')) {
      const item = /^\s*(?:- |•\s*)(.*)$/.exec(line)
      // an indented line under an item stays with it, also when its own text starts with a dash
      if (/^\s/.test(line) && out.items.length) out.items[out.items.length - 1].more.push(line.trim())
      else if (item) out.items.push({ text: item[1], more: [] })
      else out.lead = `${out.lead} ${line.trim()}`.trim()
    }
    return out
  })
}

/** Mounted once by the shell: shows the question that waits. */
export function ConfirmHost() {
  const [waiting, setWaiting] = useState<(Pending & { n: number }) | null>(null)
  const [typed, setTyped] = useState('')
  const open = useRef<Pending | null>(null)  // the question that has no answer yet
  const count = useRef(0)
  const textId = useId()
  const cancel = useRef<HTMLButtonElement>(null)
  const go = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const drop = () => { open.current?.answer(false); open.current = null }
    // a second question takes the place of the first, which is answered with no
    host = (p) => { drop(); open.current = p; setTyped(''); setWaiting({ ...p, n: ++count.current }) }
    // the page it was asked on is gone: nobody answers for it any more
    const away = () => { drop(); setWaiting(null) }
    window.addEventListener('hashchange', away)
    forget = away
    return () => { host = null; forget = null; window.removeEventListener('hashchange', away); drop() }
  }, [])
  // Where Enter lands: on Cancel when something is lost, else on the button that goes on. A field to type in comes
  // first (the dialog itself moves the focus there).
  const n = waiting?.n
  useEffect(() => { if (waiting && !waiting.typed) (waiting.danger ? cancel : go).current?.focus() }, [n])  // oxlint-disable-line react-hooks/exhaustive-deps -- once per question
  if (!waiting) return null
  const done = (yes: boolean) => { open.current = null; waiting.answer(yes); setWaiting(null) }
  const { title, body } = waiting.title ? { title: waiting.title, body: waiting.text } : parts(waiting.text)
  const ready = !waiting.typed || typed.trim() === waiting.typed
  return (
    <Modal key={waiting.n} className="narrow" title={title} stays describedBy={textId} onClose={() => done(false)}>
      <form onSubmit={(e) => { e.preventDefault(); if (ready) done(true) }}>
        <div className="stack confirm-text" id={textId}>
          {blocks(body).map((block, i) => (
            <div key={i}>
              {block.lead && <p>{block.lead}</p>}
              {block.items.length > 0 && (
                <ul className="plain-list small">
                  {block.items.map((it, j) => <li key={j}>{it.text}{it.more.map((m, k) => <div key={k} className="muted">{m}</div>)}</li>)}
                </ul>
              )}
            </div>
          ))}
          {!!waiting.usedBy?.length && (
            <div className="small"><strong>Still used by:</strong>
              <ul className="plain-list">{waiting.usedBy.map((u, k) => <li key={k}>{u}</li>)}</ul>
            </div>
          )}
          {waiting.typed && (
            <label className="field"><span className="field-label">Type <strong className="mono">{waiting.typed}</strong> to go on</span>
              <input value={typed} autoComplete="off" spellCheck={false} onChange={(e) => setTyped(e.target.value)} /></label>
          )}
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button ref={cancel} type="button" onClick={() => done(false)}>Cancel</button>
          <button ref={go} type="submit" className={waiting.danger ? 'danger' : 'primary'} disabled={!ready}>{waiting.action}</button>
        </div>
      </form>
    </Modal>
  )
}
