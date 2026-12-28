import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from './icons'

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

export function Card({ title, mark, actions, children, className, id, tabIndex }: { title?: ReactNode; mark?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; id?: string; tabIndex?: number }) {
  return (
    <section id={id} tabIndex={tabIndex} className={className ? `card ${className}` : 'card'}>
      {(title || actions) && <header className="card-head"><h2>{mark}{title}</h2><div className="card-actions">{actions}</div></header>}
      {children}
    </section>
  )
}

export type Tone = 'neutral' | 'ok' | 'bad' | 'busy' | 'warn' | 'drift' | 'off'

/** A status: a lamp and a word. Without a tone it is a quiet mark in a box. */
export function Badge({ tone = 'neutral', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>
}

/**
 * The status lamp used everywhere: steady green = running / ok, pulsing blue = busy, amber = needs attention,
 * violet = drift (spec and reality differ), red = failed, hollow = stopped, dashed = does not exist yet.
 */
export function Led({ tone, label, size }: { tone: Tone | 'none'; label?: string; size?: 'lg' }) {
  return <span className={`led led-${tone}${size ? ` led-${size}` : ''}`} role={label ? 'img' : undefined} aria-label={label} title={label} />
}

/** An error message; a "[run <id>]" marker (the API client adds it to "another job is still running") becomes a link to that run. */
export function ErrorText({ error }: { error: string }) {
  const m = /^(.*)\[run ([0-9a-f]+)\](.*)$/s.exec(error)
  return m ? <span>{m[1]}<a href={`#/jobs/${m[2]}`}>Open that run</a>{m[3]}</span> : <span>{error}</span>
}

export function ErrorBox({ error }: { error: string | null }) {
  return error ? <div className="error" role="alert"><Icon name="alert" /><ErrorText error={error} /></div> : null
}

/** The note a viewer sees where the write actions would be. */
export function ReadOnlyNote({ role = 'viewer', what }: { role?: string; what?: string }) {
  return <span className="readonly-note" role="note"><Icon name="eye" size={14} /> Read-only: your role is {role || 'viewer'}{what ? `, ${what}` : ''}.</span>
}

/** Wraps form content: with `readOnly` every input and button inside is disabled (a plain <fieldset disabled>). */
export function FormArea({ readOnly, children }: { readOnly: boolean; children: ReactNode }) {
  return <fieldset className="form-area" disabled={readOnly}>{children}</fieldset>
}

/** An empty state: what is missing and the one thing to do about it. */
export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <h2>{title}</h2>
      {children && <p className="muted">{children}</p>}
      {action}
    </div>
  )
}

/** Read-only code with a line-number gutter (numbers are not copied with the text). */
export function CodeBlock({ code }: { code: string }) {
  const lines = code.replace(/\n$/, '').split('\n')
  return (
    <pre className="code numbered" tabIndex={0}><code>{lines.map((l, i) => <span key={i} className="ln">{l}{'\n'}</span>)}</code></pre>
  )
}

/** The dialogs that are open, the topmost last: only that one answers Escape and Tab. */
const openDialogs: symbol[] = []

/**
 * What every dialog does with the keyboard: focus moves in on open and back to where it was on close,
 * Tab stays inside, Escape closes. Of several open dialogs only the topmost reacts.
 */
export function useDialogFocus(box: RefObject<HTMLElement | null>, onClose: () => void) {
  const close = useRef(onClose)
  useEffect(() => { close.current = onClose })
  useEffect(() => {
    const me = Symbol('dialog')
    openDialogs.push(me)
    const before = document.activeElement as HTMLElement | null
    const el = box.current
    const focusable = () => Array.from(el?.querySelectorAll<HTMLElement>('button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])') ?? [])
    ;(el?.querySelector<HTMLElement>('[autofocus]') ?? focusable().find((f) => f.tagName !== 'BUTTON') ?? focusable()[0] ?? el)?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (openDialogs[openDialogs.length - 1] !== me) return
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close.current() }
      if (e.key === 'Tab') {
        const f = focusable()
        if (!f.length) { e.preventDefault(); return }
        const first = f[0], last = f[f.length - 1]
        const inside = el?.contains(document.activeElement) ?? false
        if (e.shiftKey && (!inside || document.activeElement === first)) { e.preventDefault(); last.focus() }
        else if (!e.shiftKey && (!inside || document.activeElement === last)) { e.preventDefault(); first.focus() }
      }
    }
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      openDialogs.splice(openDialogs.indexOf(me), 1)
      before?.focus?.()
    }
  }, [box])
}

/**
 * A dialog: role=dialog + aria-modal, focus moves in on open and back on close, Escape and a click on
 * the backdrop close it (the click only while nothing was entered, and never with `stays`: a question is answered), Tab stays inside (useDialogFocus). It renders into the shell's #overlays layer,
 * so nothing it is opened from can clip it or hold it in a stacking order of its own.
 */
export function Modal({ title, onClose, children, className, stays, describedBy }: {
  title: string; onClose: () => void; children: ReactNode; className?: string
  /** a click beside it does not close it */
  stays?: boolean
  /** the id of the text a screen reader reads after the title */
  describedBy?: string
}) {
  const box = useRef<HTMLDivElement>(null)
  const titleId = useId()
  useDialogFocus(box, onClose)
  // a click beside a dialog closes it, but not once something was typed or ticked in it: that would be lost
  const touched = useRef(false)
  return createPortal(
    <div className="modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget && !touched.current && !stays) onClose() }}>
      <div ref={box} onInput={() => { touched.current = true }} onChange={() => { touched.current = true }} className={className ? `modal ${className}` : 'modal'} role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={describedBy} tabIndex={-1}>
        <section className="card">
          <header className="card-head"><h2 id={titleId}>{title}</h2>
            <button className="icon-btn" aria-label="Close" onClick={onClose}><Icon name="x" /></button></header>
          {children}
        </section>
      </div>
    </div>,
    document.getElementById('overlays') ?? document.body,
  )
}

/**
 * A list as text (one item per line, or comma separated). Keeps what you type, so a trailing comma
 * or a new empty line survives; the parsed list is reported on every change.
 */
export function ListInput({ value, onChange, rows, placeholder, className }: { value: unknown; onChange: (v: string[]) => void; rows?: number; placeholder?: string; className?: string }) {
  const list = Array.isArray(value) ? value.map(String) : []
  const [text, setText] = useState(() => (rows ? list.join('\n') : list.join(', ')))
  const [focused, setFocused] = useState(false)
  // follow outside changes (another draft loaded) while the field is not being edited
  const shown = focused || sameList(textToList(text), list) ? text : (rows ? list.join('\n') : list.join(', '))
  const change = (t: string) => { setText(t); onChange(textToList(t)) }
  const common = { value: shown, placeholder, className, onFocus: () => { setText(shown); setFocused(true) }, onBlur: () => setFocused(false) }
  return rows
    ? <textarea rows={rows} {...common} onChange={(e) => change(e.target.value)} />
    : <input {...common} onChange={(e) => change(e.target.value)} />
}
const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((x, i) => x === b[i])

export const textToList = (s: string) => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean)

/** The shape of a page until its parts are there, so nothing jumps when they come. */
export function PageSkeleton({ title }: { title?: string }) {
  return (
    <>
      <header className="page-head"><div>{title ? <h1>{title}</h1> : <span className="skel" style={{ width: 180, height: 30 }} />}
        <div className="page-facts"><span className="fact" role="status">Loading…</span></div></div></header>
      <div className="stack" aria-hidden="true"><span className="skel" style={{ height: 118 }} /><span className="skel" style={{ height: 320 }} /></div>
    </>
  )
}
