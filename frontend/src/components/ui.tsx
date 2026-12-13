import type { ReactNode } from 'react'
import { Icon } from './icons'

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

export function Card({ title, actions, children, className, id }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; id?: string }) {
  return (
    <section id={id} className={className ? `card ${className}` : 'card'}>
      {(title || actions) && <header className="card-head"><h3>{title}</h3><div className="card-actions">{actions}</div></header>}
      {children}
    </section>
  )
}

export type Tone = 'neutral' | 'ok' | 'bad' | 'busy' | 'warn' | 'drift' | 'off'

/** A status label. Toned badges carry a small LED in front of the text. */
export function Badge({ tone = 'neutral', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>
}

/**
 * The status lamp used everywhere: steady green = running / ok, pulsing blue = busy, amber = needs attention,
 * magenta = drift (spec and reality differ), red = failed, hollow = stopped, dashed = does not exist yet.
 */
export function Led({ tone, label, size }: { tone: Tone | 'none'; label?: string; size?: 'lg' }) {
  return <span className={`led led-${tone}${size ? ` led-${size}` : ''}`} role={label ? 'img' : undefined} aria-label={label} title={label} />
}

export function ErrorBox({ error }: { error: string | null }) {
  return error ? <div className="error" role="alert"><Icon name="alert" />{error}</div> : null
}

/** An empty state: what is missing and the one thing to do about it. */
export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <h3>{title}</h3>
      {children && <p className="muted">{children}</p>}
      {action}
    </div>
  )
}

/** Read-only code with a line-number gutter (numbers are not copied with the text). */
export function CodeBlock({ code }: { code: string }) {
  const lines = code.replace(/\n$/, '').split('\n')
  return (
    <pre className="code numbered"><code>{lines.map((l, i) => <span key={i} className="ln">{l}{'\n'}</span>)}</code></pre>
  )
}

export const listToText = (v: unknown) => (Array.isArray(v) ? v.join('\n') : '')
export const textToList = (s: string) => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean)
