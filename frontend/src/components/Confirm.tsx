import { useEffect, useState } from 'react'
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
}
type Pending = Question & { text: string; answer: (yes: boolean) => void }

let host: ((p: Pending) => void) | null = null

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
  const end = text.search(/[?\n]/)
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
      if (item) out.items.push({ text: item[1], more: [] })
      else if (/^\s/.test(line) && out.items.length) out.items[out.items.length - 1].more.push(line.trim())
      else out.lead = `${out.lead} ${line.trim()}`.trim()
    }
    return out
  })
}

/** Mounted once by the shell: shows the question that waits. */
export function ConfirmHost() {
  const [waiting, setWaiting] = useState<Pending | null>(null)
  const [typed, setTyped] = useState('')
  useEffect(() => {
    host = (p) => { setTyped(''); setWaiting((cur) => { cur?.answer(false); return p }) }
    return () => { host = null }
  }, [])
  if (!waiting) return null
  const done = (yes: boolean) => { waiting.answer(yes); setWaiting(null) }
  const { title, body } = parts(waiting.text)
  const ready = !waiting.typed || typed.trim() === waiting.typed
  return (
    <Modal className="narrow" title={title} onClose={() => done(false)}>
      <form onSubmit={(e) => { e.preventDefault(); if (ready) done(true) }}>
        <div className="stack confirm-text">
          {blocks(body).map((block, i) => (
            <div key={i}>
              {block.lead && <p>{block.lead}</p>}
              {block.items.length > 0 && (
                <ul className="plain-list small">
                  {block.items.map((it, j) => <li key={j}>{it.text}{it.more.map((m) => <div key={m} className="muted">{m}</div>)}</li>)}
                </ul>
              )}
            </div>
          ))}
          {!!waiting.usedBy?.length && (
            <div className="small"><strong>Still used by:</strong>
              <ul className="plain-list">{waiting.usedBy.map((u) => <li key={u}>{u}</li>)}</ul>
            </div>
          )}
          {waiting.typed && (
            <label className="field"><span className="field-label">Type <strong className="mono">{waiting.typed}</strong> to go on</span>
              <input autoFocus value={typed} autoComplete="off" spellCheck={false} onChange={(e) => setTyped(e.target.value)} /></label>
          )}
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button type="button" onClick={() => done(false)}>Cancel</button>
          <button type="submit" className={waiting.danger ? 'danger' : 'primary'} disabled={!ready}>{waiting.action}</button>
        </div>
      </form>
    </Modal>
  )
}
