import { useEffect, useState } from 'react'
import { ask } from './Confirm'
import { api } from '../api'
import type { EnvSubjects, MachineAccess, MachineGroup, MachineRight, MachineRef } from '../types'
import { Icon } from './icons'
import { Card, ErrorBox, Field, Modal } from './ui'

const RIGHTS: MachineRight[] = ['read', 'run', 'delete']
const label = (subject: string) => subject.replace(/^token:/, 'token ').replace(/^user:/, '')
const slug = (name: string) => name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40)

/** Who works on which machines. Everybody reaches every machine until a group names them; then only its machines. */
export function MachineGroups() {
  const [data, setData] = useState<MachineAccess | null>(null)
  const [machines, setMachines] = useState<MachineRef[]>([])
  const [who, setWho] = useState<EnvSubjects | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [edit, setEdit] = useState<MachineGroup | 'new' | null>(null)
  useEffect(() => {
    api.machineGroups().then(setData).catch((e) => setError(e.message))
    api.machines().then(setMachines).catch(() => {})
    api.envSubjects().then(setWho).catch(() => {})
  }, [])

  const open = async (subject: string) => {
    if (!await ask(`Give ${label(subject)} access to every machine?\n\nThey leave their machine groups, and their role alone says what they may do.`, { action: 'Give access' })) return
    setError(null)
    try { setData(await api.limitMachines(subject, false)) } catch (e) { setError((e as Error).message) }
  }
  const subjects = who ? [...who.users.filter((u) => u.role !== 'admin').map((u) => `user:${u.name}`), ...who.tokens.filter((t) => t.scope !== 'admin').map((t) => `token:${t.name}`)] : []

  return (
    <Card title="Machine groups" actions={<button onClick={() => setEdit('new')}><Icon name="plus" />Add group</button>}>
      <ErrorBox error={error} />
      <p className="muted small">Users and API tokens reach every machine, within their role. Whoever is in a group reaches only the machines of their groups. Admins are never limited.</p>
      {!data ? !error && <p className="muted">Loading…</p> : data.groups.length === 0 ? <p className="muted">No groups yet.</p> : (
        <table className="table fold">
          <thead><tr><th>Group</th><th>Machines</th><th>Access</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {data.groups.map((g) => (
              <tr key={g.id}>
                <td><strong>{g.name}</strong><div className="muted small mono">{g.id}</div></td>
                <td>{g.machines.length ? <div className="chips">{g.machines.map((m) => <span key={m} className="chip">{m}</span>)}</div> : <span className="muted small">none</span>}</td>
                <td className="small">{g.access.length ? g.access.map((a) => <div key={a.subject}><strong className="mono">{label(a.subject)}</strong>: {a.rights.join(', ')}</div>) : <span className="muted">nobody</span>}</td>
                <td><div className="row gap" style={{ justifyContent: 'flex-end' }}><button onClick={() => setEdit(g)}>Edit</button></div></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {!!data?.limited.length && (
        <div className="stack-tight">
          <span className="small">Limited to their groups:</span>
          <div className="chips">
            {data.limited.map((s) => <span key={s} className="chip">{label(s)} <button className="link small" onClick={() => open(s)}>every machine…</button></span>)}
          </div>
        </div>
      )}
      {edit && <GroupEditor initial={edit === 'new' ? null : edit} taken={(data?.groups ?? []).map((g) => g.id)} machines={machines.map((m) => m.name)} subjects={subjects}
        onClose={() => setEdit(null)} onDone={(d) => { setData(d); setEdit(null) }} />}
    </Card>
  )
}

function GroupEditor({ initial, taken, machines, subjects, onClose, onDone }: {
  initial: MachineGroup | null; taken: string[]; machines: string[]; subjects: string[]; onClose: () => void; onDone: (d: MachineAccess) => void
}) {
  const [g, setG] = useState<MachineGroup>(initial ?? { id: '', name: '', machines: [], access: [] })
  const [error, setError] = useState<string | null>(null)
  const id = initial?.id ?? slug(g.name)
  const clash = !initial && taken.includes(id)
  // names that are not in the spec stay visible, so nobody keeps a machine by accident
  const names = [...new Set([...machines, ...g.machines])].sort()
  const toggle = <T,>(list: T[], x: T) => (list.includes(x) ? list.filter((y) => y !== x) : [...list, x])
  const setRights = (subject: string, r: MachineRight) => setG({ ...g, access: g.access.map((a) => (a.subject === subject ? { ...a, rights: toggle(a.rights, r) } : a)) })
  const act = async (f: () => Promise<MachineAccess>) => { setError(null); try { onDone(await f()) } catch (e) { setError((e as Error).message) } }
  const remove = async () => { if (await ask(`Delete the group ${g.name}?\n\nIts members stay limited: they lose these machines and reach no others instead.`, { action: 'Delete', danger: true, usedBy: (initial?.access ?? []).map((a) => label(a.subject)) })) void act(() => api.deleteMachineGroup(id)) }
  const free = subjects.filter((s) => !g.access.some((a) => a.subject === s))

  return (
    <Modal title={initial ? `Machine group ${initial.name}` : 'New machine group'} onClose={onClose}>
      <div className="form">
        <ErrorBox error={error} />
        <Field label="Name" hint={clash ? 'There is a group with this name already.' : undefined}>
          <input autoFocus value={g.name} placeholder="Test machines" onChange={(e) => setG({ ...g, name: e.target.value })} />
        </Field>
        <div role="group" aria-label="Machines">
          <span className="field-label">Machines</span>
          {names.length === 0 && <p className="muted small">There is no machine yet.</p>}
          <div className="row gap wrap">
            {names.map((m) => <label key={m} className="check"><input type="checkbox" checked={g.machines.includes(m)} onChange={() => setG({ ...g, machines: toggle(g.machines, m) })} /> {m}{!machines.includes(m) && <span className="muted small"> (not in the spec)</span>}</label>)}
          </div>
        </div>
        <div>
          <span className="field-label">Access</span>
          <p className="muted small"><strong>read</strong> sees the machine, <strong>run</strong> also changes its size and software and starts runs, <strong>delete</strong> destroys or replaces it and takes it out of the spec. The role still applies: a viewer only reads.</p>
          {g.access.length === 0 && <p className="small">Nobody yet.</p>}
          <table className="table small"><tbody>
            {g.access.map((a) => (
              <tr key={a.subject}>
                <td className="mono">{label(a.subject)}</td>
                <td><div className="row gap">{RIGHTS.map((r) => (
                  <label key={r} className="check"><input type="checkbox" aria-label={`${label(a.subject)}: ${r}`} disabled={r === 'read'} checked={r === 'read' || a.rights.includes(r)} onChange={() => setRights(a.subject, r)} /> {r}</label>
                ))}</div></td>
                <td style={{ textAlign: 'right' }}><button className="icon-btn" aria-label={`Remove ${label(a.subject)}`} onClick={() => setG({ ...g, access: g.access.filter((x) => x !== a) })}><Icon name="x" /></button></td>
              </tr>
            ))}
          </tbody></table>
          <select value="" aria-label="Add a user or token" onChange={(e) => { if (e.target.value) setG({ ...g, access: [...g.access, { subject: e.target.value, rights: ['read'] }] }) }}>
            <option value="">Add a user or token…</option>
            {free.map((s) => <option key={s} value={s}>{label(s)}</option>)}
          </select>
        </div>
        <div className="row gap between">
          <span>{initial && <button className="danger" onClick={remove}>Delete group</button>}</span>
          <span className="row gap">
            <button onClick={onClose}>Cancel</button>
            <button className="primary" disabled={!id || clash} onClick={() => act(() => api.saveMachineGroup({ ...g, id }))}>{initial ? 'Save' : 'Create'}</button>
          </span>
        </div>
      </div>
    </Modal>
  )
}
