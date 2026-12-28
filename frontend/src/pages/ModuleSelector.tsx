import { useMemo } from 'react'
import { ask } from '../components/Confirm'
import { api } from '../api'
import { hubOf } from '../hub'
import { InputField } from '../components/ModuleInputs'
import { WhatItDoes } from '../components/ModuleWork'
import { Icon } from '../components/icons'
import { AddCopy, baseId, inputOf, isStored, moduleKey, moduleLabel, pickable } from '../modules'
import { go } from '../router'
import { ModIcon } from '../components/looks'
import type { Baseline, Module, ModuleSelection } from '../types'

/**
 * The modules of one machine (VM or physical host): the baseline switch, then every module with its inputs.
 * `saved`: the modules of the saved spec; those that say how can be removed from the machine by a run (not while
 * there are unsaved changes: `dirty`).
 * `note`: shown instead of the usual hint while the machine does not take the baseline.
 */
/** The modules an app brings, by app: `[app id, module keys]`. */
export function byApp(effective: { id: string; source: string }[] = []): [string, string[]][] {
  const out = new Map<string, string[]>()
  for (const m of effective) if (m.source.startsWith('app:')) out.set(m.source.slice(4), [...(out.get(m.source.slice(4)) ?? []), m.id])
  return [...out]
}

export default function ModuleSelector({ name, modules, getsBaseline, baseline, catalog, secretsSet, saved, dirty, note, fromApps, onError, onChange }: {
  name: string; modules: ModuleSelection[]; getsBaseline: boolean; baseline: Baseline | null; catalog: Module[]; secretsSet: string[]
  saved?: ModuleSelection[]; dirty?: boolean; note?: string; onError?: (message: string) => void
  /** the modules the apps on this machine bring (source `app:<id>` of the saved machine): shown, changed on the app */
  fromApps?: { id: string; source: string }[]
  onChange: (patch: { modules?: ModuleSelection[]; baseline?: boolean }) => void
}) {
  const byCategory = useMemo(() => {
    const m: Record<string, Module[]> = {}
    pickable(catalog, modules).forEach((a) => (m[a.category] ??= []).push(a))
    return m
  }, [catalog, modules])
  const excluded = !!baseline?.exclude.includes(name)
  const apps = byApp(fromApps)
  const toggleModule = (id: string) => {
    const has = modules.some((a) => a.id === id)
    onChange({ modules: has ? modules.filter((a) => a.id !== id) : [...modules, { id, inputs: {} }] })
  }
  const setInput = (sel: ModuleSelection, key: string, value: unknown) =>
    onChange({ modules: modules.map((a) => (a === sel ? { ...a, inputs: { ...a.inputs, [key]: value } } : a)) })
  const takeOff = async (mod: Module, sel: ModuleSelection) => {
    const label = moduleLabel(moduleKey(sel), mod.name)
    if (!await ask(`Remove ${label} from ${name}?\n\nA run does this on the machine now:\n${mod.remove!.map((s) => `- ${s}`).join('\n')}\n\nThen it leaves the spec, with its stored secrets. The module's notes say what stays on the machine.`, { action: 'Remove from the machine', danger: true })) return
    try { go(`/jobs/${(await api.startJob('module-remove', name, { module: moduleKey(sel) })).id}`) } catch (e) { onError?.((e as Error).message) }
  }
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
              const key = moduleKey(b)
              const own = modules.some((x) => moduleKey(x) === key)
              return <a key={key} className="chip" href={`#/modules/${b.id}`} title={own ? 'Also selected below: the values below win' : ''}>{moduleLabel(key, m?.name)}{own ? ' (own values)' : ''}</a>
            })}
          </div>
          <div className="muted small">{excluded ? 'Excluded in the baseline settings.' : !getsBaseline && note ? note : 'Runs before the modules below. Edit it under Modules → Baseline.'}</div>
        </div>
      )}
      {apps.length > 0 && (
        <div className="baseline-note">
          <strong>From apps</strong>
          {apps.map(([app, keys]) => (
            <div key={app} className="chips">
              <a className="chip tag" href={`#/apps/${encodeURIComponent(app)}`}><Icon name="grid" size={11} /> {app}</a>
              {keys.map((key) => <a key={key} className="chip" href={`#/modules/${baseId(key)}`}>{moduleLabel(key, catalog.find((x) => x.id === baseId(key))?.name)}</a>)}
            </div>
          ))}
          <div className="muted small">These run on this machine because an app brings them. Their values are set on the app, not here; the same module ticked below as well runs with the values below (a copy only when it has the same name).</div>
        </div>
      )}
      {Object.entries(byCategory).map(([cat, mods]) => (
        <div key={cat}>
          <h3 className="muted">{cat}</h3>
          {mods.map((mod) => {
            const sels = modules.filter((a) => a.id === mod.id)
            const sel = sels[0]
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
                      <div key={r} className="bad-text small">Needs the {r} module too. {catalog.some((x) => x.id === r)
                        ? <button className="link small" onClick={(e) => { e.preventDefault(); toggleModule(r) }}>Add {r}</button>
                        : <>It is not in the workspace: <a href="#/modules/~hub">get it from the hub</a>, then add it here.</>}</div>
                    ))}
                    {sel && clash.map((r) => <div key={r} className="bad-text small">Conflicts with {r} on the same machine.</div>)}
                  </div>
                  <a className="muted small" href={`#/modules/${mod.id}`} onClick={(e) => e.stopPropagation()}>module page</a>
                </label>
                <WhatItDoes m={mod} />
                {sels.map((s) => {
                  const removable = !!mod.remove?.length && !!saved?.some((x) => moduleKey(x) === moduleKey(s))
                  return (inputs.length > 0 || s.instance || sels.length > 1 || removable) && (
                    <div key={moduleKey(s)} className="app-vars">
                      {(s.instance || sels.length > 1) && (
                        <div className="row between center">
                          <strong className="mono">{s.instance ?? 'without a name'}</strong>
                          <button className="icon-btn" title="Take this copy out of the list" onClick={() => onChange({ modules: modules.filter((x) => x !== s) })}><Icon name="trash" size={14} /></button>
                        </div>
                      )}
                      {inputs.map(([key]) => (
                        <InputField key={key} name={key} module={mod.id} machine={name} spec={inputOf(mod, s, key)} value={s.inputs[key]} isSet={isStored(secretsSet, s, key)}
                          onChange={(val) => setInput(s, key, val)} />
                      ))}
                      {removable && (
                        <div className="row gap center">
                          <button className="danger small" disabled={dirty} title={dirty ? 'Save or discard your changes first' : undefined} onClick={() => takeOff(mod, s)}>Remove from the machine…</button>
                          <span className="muted small">Only unticking it leaves what it set up in place.</span>
                        </div>
                      )}
                    </div>
                  )
                })}
                {sel && mod.instances && <div className="app-vars"><AddCopy mod={mod} taken={modules.map(moduleKey)} onAdd={(n) => onChange({ modules: [...modules, n] })} /></div>}
              </div>
            )
          })}
        </div>
      ))}
    </div>
  )
}
