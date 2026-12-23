import { Field, ListInput } from './ui'
import { SecretRefButton } from './SecretRef'
import NfsShares from './NfsShares'
import type { ModuleInput } from '../types'

/** One module input as a form field, by its type. Secrets show whether a value is stored.
 *  `module` and `machine`: whose input it is, for suggestions from what is connected (the NFS shares of a NAS). */
export function InputField({ name, spec, value, isSet, module, machine, onChange }: { name: string; spec: ModuleInput; value: unknown; isSet: boolean; module?: string; machine?: string; onChange: (v: unknown) => void }) {
  const current = value ?? spec.default
  const label = (spec.label || name) + (spec.required ? ' *' : '')
  switch (spec.type) {
    case 'bool':
      return <label className="check" title={spec.help}><input type="checkbox" checked={!!current} onChange={(e) => onChange(e.target.checked)} /> {label}</label>
    case 'list':
      return <Field label={label} hint={spec.help || 'One per line'}><ListInput rows={3} value={current} onChange={onChange} /></Field>
    case 'text': {
      const text = String(current ?? '')
      const add = (line: string) => onChange(`${text}${text && !text.endsWith('\n') ? '\n' : ''}${line}\n`)
      const shares = module === 'nfs' && name === 'mounts'
      return <>
        {shares && <NfsShares text={text} machine={machine} onAdd={add} />}
        <Field label={label} hint={spec.help}>
          <div className="with-ref">
            <textarea className="mono" rows={shares ? 4 : 8} value={text} placeholder={shares ? spec.placeholder : undefined} onChange={(e) => onChange(e.target.value)} />
            <SecretRefButton multiline onInsert={add} />
          </div>
        </Field>
      </>
    }
    case 'int':
      return <Field label={label} hint={spec.help}><input type="number" value={Number(current ?? 0)} onChange={(e) => onChange(Number(e.target.value))} /></Field>
    case 'choice':
      return <Field label={label} hint={spec.help}>
        <select value={String(current ?? '')} onChange={(e) => onChange(e.target.value)}>
          {spec.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      </Field>
    case 'secret': {
      const ref = typeof value === 'string' && (value.startsWith('${secret:') || value.startsWith('vault:'))
      return <Field label={label} hint={isSet ? 'Set. Stored outside git; leave empty to keep it.' : spec.help || 'Stored outside git, never committed. Or use a secret from the secret store (key button).'}>
        <div className="with-ref">
          <input type={ref ? 'text' : 'password'} className={ref ? 'mono' : undefined} value={String(value ?? '')} placeholder={isSet ? '•••••••• (set)' : 'value or ${secret:name}'} onChange={(e) => onChange(e.target.value)} />
          <SecretRefButton onInsert={onChange} />
        </div>
      </Field>
    }
    default:
      return <Field label={label} hint={spec.help}>
        <div className="with-ref">
          <input value={String(current ?? '')} placeholder={spec.placeholder} onChange={(e) => onChange(e.target.value)} />
          <SecretRefButton onInsert={(r) => onChange(`${String(value ?? '')}${r}`)} />
        </div>
      </Field>
  }
}
