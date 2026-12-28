import { useState } from 'react'
import { Icon } from './components/icons'
import type { Module, ModuleInput, ModuleSelection } from './types'

const COPY_NAME = /^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$/

/** What tells the modules of one machine apart: the id, or `<id>@<instance>` for one of several copies. */
export const moduleKey = (m: Pick<ModuleSelection, 'id' | 'instance'>) => (m.instance ? `${m.id}@${m.instance}` : m.id)
/** The module behind a key: `compose-app@paperless` -> `compose-app`. */
export const baseId = (key: string) => key.split('@')[0]
/** `Docker Compose app: paperless` for a copy, the plain name otherwise. */
export const moduleLabel = (key: string, name: string | undefined) => {
  const [id, copy] = key.split('@')
  if (id === 'proxer-users') return copy ? 'Users of this machine' : 'Users'  // Proxer's own (backend/proxer/builtin)
  return copy ? `${name ?? id}: ${copy}` : name ?? id
}
/** The modules a person can choose: without those Proxer adds by itself for apps, unless one was chosen before. */
export const pickable = (mods: Module[], chosen: Pick<ModuleSelection, 'id'>[] = []) =>
  mods.filter((m) => !m.helper_for?.length || chosen.some((x) => x.id === m.id))
/** Whether a secret input of this module is stored; `<module>_<key>` is the form of older versions. */
export const isStored = (secretsSet: string[], m: Pick<ModuleSelection, 'id' | 'instance'>, key: string) =>
  secretsSet.includes(`${moduleKey(m)}/${key}`) || (!m.instance && secretsSet.includes(`${m.id.replace(/-/g, '_')}_${key}`))
/** An input as this copy sees it: the one that tells copies apart starts with the copy's name. */
export const inputOf = (mod: Module, m: ModuleSelection, key: string): ModuleInput =>
  (m.instance && key === mod.instances ? { ...mod.inputs[key], default: m.instance } : mod.inputs[key])

/** "Add another" for a module that can be on a machine several times: the new copy needs a name first. */
export function AddCopy({ mod, taken, onAdd }: { mod: Module; taken: string[]; onAdd: (m: ModuleSelection) => void }) {
  const [name, setName] = useState<string | null>(null)
  if (name === null) return <button className="link small" onClick={() => setName('')}><Icon name="plus" size={12} /> Add another {mod.name}</button>
  const problem = !name ? null : !COPY_NAME.test(name) ? 'Lowercase letters, digits and dashes, up to 32 characters.'
    : taken.includes(moduleKey({ id: mod.id, instance: name })) ? 'There is a copy with this name already.' : null
  const add = () => { if (name && !problem) { onAdd({ id: mod.id, instance: name, inputs: {} }); setName(null) } }
  return (
    <div className="stack tight">
      <div className="row gap center">
        <input className="mono" autoFocus aria-label="Name of the copy" placeholder="Name of the copy, e.g. paperless" value={name} onChange={(e) => setName(e.target.value.toLowerCase())}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add() } }} />
        <button disabled={!name || !!problem} onClick={add}>Add</button>
        <button className="link small" onClick={() => setName(null)}>Cancel</button>
      </div>
      {problem && <span className="bad-text small">{problem}</span>}
    </div>
  )
}
