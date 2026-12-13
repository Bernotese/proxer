import { Field, ListInput } from './ui'
import type { ModuleInput } from '../types'

/** One module input as a form field, by its type. Secrets show whether a value is stored. */
export function InputField({ name, spec, value, isSet, onChange }: { name: string; spec: ModuleInput; value: unknown; isSet: boolean; onChange: (v: unknown) => void }) {
  const current = value ?? spec.default
  const label = (spec.label || name) + (spec.required ? ' *' : '')
  switch (spec.type) {
    case 'bool':
      return <label className="check" title={spec.help}><input type="checkbox" checked={!!current} onChange={(e) => onChange(e.target.checked)} /> {label}</label>
    case 'list':
      return <Field label={label} hint={spec.help || 'One per line'}><ListInput rows={3} value={current} onChange={onChange} /></Field>
    case 'text':
      return <Field label={label} hint={spec.help}><textarea className="mono" rows={8} value={String(current ?? '')} onChange={(e) => onChange(e.target.value)} /></Field>
    case 'int':
      return <Field label={label} hint={spec.help}><input type="number" value={Number(current ?? 0)} onChange={(e) => onChange(Number(e.target.value))} /></Field>
    case 'choice':
      return <Field label={label} hint={spec.help}>
        <select value={String(current ?? '')} onChange={(e) => onChange(e.target.value)}>
          {spec.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      </Field>
    case 'secret':
      return <Field label={label} hint={isSet ? 'Set. Stored outside git; leave empty to keep it.' : spec.help || 'Stored outside git, never committed. Use vault:<name> to point at a secret from the Secrets page.'}>
        <input type="password" value={String(value ?? '')} placeholder={isSet ? '•••••••• (set)' : 'value or vault:<name>'} onChange={(e) => onChange(e.target.value)} />
      </Field>
    default:
      return <Field label={label} hint={spec.help}><input value={String(current ?? '')} placeholder={spec.placeholder} onChange={(e) => onChange(e.target.value)} /></Field>
  }
}
