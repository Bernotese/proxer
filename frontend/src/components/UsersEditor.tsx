import { useState } from 'react'
import { api } from '../api'
import { go } from '../router'
import type { Baseline, LoginUser } from '../types'
import { Icon } from './icons'
import SshKeysInput from './SshKeysInput'
import { ErrorBox, Field } from './ui'

/**
 * The accounts of people: of the baseline (without `name`) or of one machine, where those of the baseline are listed
 * as well. An empty list is not the same as none: what was on it is taken off the machine.
 */
export function UsersEditor({ value, onChange, baseline, name }: {
  value: LoginUser[] | null | undefined; onChange: (v: LoginUser[] | null) => void; baseline?: Baseline | null; name?: string
}) {
  const [had] = useState(value != null)
  const users = value ?? []
  const set = (next: LoginUser[]) => onChange(next.length || had ? next : null)
  const change = (i: number, p: Partial<LoginUser>) => set(users.map((u, j) => (j === i ? { ...u, ...p } : u)))
  const shared = baseline?.enabled && !(name && baseline.exclude.includes(name)) ? (baseline.users ?? []).filter((u) => !users.some((x) => x.name === u.name)) : []
  return (
    <div className="users">
      {users.map((u, i) => (
        <div key={i} className="users-one">
          <Field label="Name"><input className="mono" value={u.name} placeholder="alice" autoCapitalize="none" spellCheck={false} onChange={(e) => change(i, { name: e.target.value.trim().toLowerCase() })} /></Field>
          <Field label="SSH public keys" hint="One per line. One you take out is taken off the machine."><SshKeysInput value={u.ssh_keys} onChange={(ssh_keys) => change(i, { ssh_keys })} /></Field>
          <div className="row between center">
            <label className="check"><input type="checkbox" checked={u.sudo} onChange={(e) => change(i, { sudo: e.target.checked })} /> May use sudo, without a password</label>
            <button type="button" className="small" onClick={() => set(users.filter((_, j) => j !== i))}>Remove</button>
          </div>
        </div>
      ))}
      {shared.length > 0 && <p className="muted small">From the baseline: {shared.map((u) => u.name).join(', ')}. <a href="#/modules/~baseline">Edit</a></p>}
      <div className="row gap center">
        <button type="button" className="small" onClick={() => set([...users, { name: '', ssh_keys: [], sudo: false }])}><Icon name="plus" size={13} /> Add a user</button>
        <span className="muted small">{had && !users.length ? 'The next rollout removes the accounts that were here.' : 'Set up with the next rollout, without a restart.'}</span>
      </div>
    </div>
  )
}

/** The account Proxer itself works with: shown, not a choice. An older machine may still have another one. */
export function ServiceLogin({ name, user, script }: { name: string | null; user: string; script?: boolean }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const move = async () => {
    setBusy(true); setError(null)
    try { go(`/jobs/${(await api.startJob('service-user', name)).id}`) } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  const old = user !== 'proxer'
  return (
    <>
      <p className="small">Proxer logs in as <code>{user}</code>{old ? '.' : ', on every machine. It cannot be changed.'}</p>
      {old && name && (
        <div className="row gap center">
          <button type="button" className="small" disabled={busy} onClick={() => void move()}>{busy ? 'Starting…' : 'Move it to proxer'}</button>
          <span className="muted small">Switches only when the new login works. The account {user} stays.</span>
        </div>
      )}
      {script && name && <p className="small"><a href={`/api/vms/${encodeURIComponent(name)}/login-script`} download>Login script</a> <span className="muted">for a machine Proxer cannot log in to: run it there with sudo bash.</span></p>}
      <ErrorBox error={error} />
    </>
  )
}
