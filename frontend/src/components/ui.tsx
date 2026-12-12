import type { ReactNode } from 'react'

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

export function Card({ title, actions, children }: { title?: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && <header className="card-head"><h3>{title}</h3><div>{actions}</div></header>}
      {children}
    </section>
  )
}

export function Badge({ tone = 'neutral', children }: { tone?: 'neutral' | 'ok' | 'bad' | 'busy'; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>
}

export function ErrorBox({ error }: { error: string | null }) {
  return error ? <div className="error">{error}</div> : null
}

export function CodeBlock({ code }: { code: string }) {
  return <pre className="code">{code}</pre>
}

export const listToText = (v: unknown) => (Array.isArray(v) ? v.join('\n') : '')
export const textToList = (s: string) => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean)
