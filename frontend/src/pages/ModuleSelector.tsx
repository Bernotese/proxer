import { useMemo } from 'react'
import { hubOf } from '../hub'
import { InputField } from '../components/ModuleInputs'
import { ModIcon } from './Modules'
import type { Baseline, Module, ModuleSelection } from '../types'

/**
 * The modules of one machine (VM or physical host): the baseline switch, then every module with its inputs.
 * `note`: shown instead of the usual hint while the machine does not take the baseline.
 */
export default function ModuleSelector({ name, modules, getsBaseline, baseline, catalog, secretsSet, note, onChange }: {
  name: string; modules: ModuleSelection[]; getsBaseline: boolean; baseline: Baseline | null; catalog: Module[]; secretsSet: string[]
  note?: string; onChange: (patch: { modules?: ModuleSelection[]; baseline?: boolean }) => void
}) {
  const byCategory = useMemo(() => {
    const m: Record<string, Module[]> = {}
    catalog.forEach((a) => (m[a.category] ??= []).push(a))
    return m
  }, [catalog])
  const excluded = !!baseline?.exclude.includes(name)
  const toggleModule = (id: string) => {
    const has = modules.some((a) => a.id === id)
    onChange({ modules: has ? modules.filter((a) => a.id !== id) : [...modules, { id, inputs: {} }] })
  }
  const setInput = (id: string, key: string, value: unknown) =>
    onChange({ modules: modules.map((a) => (a.id === id ? { ...a, inputs: { ...a.inputs, [key]: value } } : a)) })
  // What runs on this machine as edited (not yet saved): the baseline unless opted out or excluded, then its own.
  const effective = new Set([...(baseline?.enabled && getsBaseline && !excluded ? baseline.modules.map((b) => b.id) : []), ...modules.map((m) => m.id)])
  return (
    <div className="apps">
      {baseline && baseline.enabled && baseline.modules.length > 0 && (
        <div className={getsBaseline && !excluded ? 'baseline-note' : 'baseline-note off'}>
          <div className="row between center">
            <strong>Baseline</strong>
            <label className="check small"><input type="checkbox" checked={getsBaseline} onChange={(e) => onChange({ baseline: e.target.checked })} /> This machine gets the baseline</label>
          </div>
          <div className="chips">
            {baseline.modules.map((b) => {
              const m = catalog.find((x) => x.id === b.id)
              const own = modules.some((x) => x.id === b.id)
              return <a key={b.id} className="chip" href={`#/modules/${b.id}`} title={own ? 'Also selected below: the values below win' : ''}>{m ? m.name : b.id}{own ? ' (own values)' : ''}</a>
            })}
          </div>
          <div className="muted small">{excluded ? 'Excluded in the baseline settings.' : !getsBaseline && note ? note : 'Runs before the modules below. Edit it under Modules → Baseline.'}</div>
        </div>
      )}
      {Object.entries(byCategory).map(([cat, mods]) => (
        <div key={cat}>
          <h4 className="muted">{cat}</h4>
          {mods.map((mod) => {
            const sel = modules.find((a) => a.id === mod.id)
            const inputs = Object.entries(mod.inputs)
            const missing = mod.requires.filter((r) => !effective.has(r))
            const clash = mod.conflicts.filter((r) => effective.has(r))
            return (
              <div key={mod.id} className={sel ? 'app selected' : 'app'}>
                <label className="app-head">
                  <input type="checkbox" checked={!!sel} onChange={() => toggleModule(mod.id)} />
                  <ModIcon m={mod} size={14} />
                  <div className="grow">
                    <strong>{mod.name}</strong>{hubOf(mod).state !== 'hub' && <span className="chip tag"> {hubOf(mod).state === 'own' ? 'own' : 'modified'}</span>}
                    {mod.in_baseline && <span className="chip"> baseline</span>}
                    <div className="muted small">{mod.description}</div>
                    {sel && missing.map((r) => (
                      <div key={r} className="bad-text small">Needs the {r} module too. <button className="link small" onClick={(e) => { e.preventDefault(); toggleModule(r) }}>Add {r}</button></div>
                    ))}
                    {sel && clash.map((r) => <div key={r} className="bad-text small">Conflicts with {r} on the same machine.</div>)}
                  </div>
                  <a className="muted small" href={`#/modules/${mod.id}`} onClick={(e) => e.stopPropagation()}>details</a>
                </label>
                {sel && inputs.length > 0 && (
                  <div className="app-vars">
                    {inputs.map(([key, spec]) => (
                      <InputField key={key} name={key} spec={spec} value={sel.inputs[key]}
                        isSet={secretsSet.includes(`${mod.id}/${key}`) || secretsSet.includes(`${mod.id.replace(/-/g, '_')}_${key}`)}
                        onChange={(val) => setInput(mod.id, key, val)} />
                    ))}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      ))}
    </div>
  )
}
