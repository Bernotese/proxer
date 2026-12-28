import { useEffect, useState } from 'react'
import { saved } from '../components/Saved'
import { ask } from '../components/Confirm'
import { api } from '../api'
import { Badge, Card, ErrorBox, Field, Led, Modal } from '../components/ui'
import { Icon } from '../components/icons'
import { LoginProvider } from '../components/LoginProvider'
import { MachineGroups } from '../components/MachineGroups'
import { TokensCard } from '../components/TokensCard'
import { useMe } from '../me'
import { useSection } from '../settingsDraft'
import type { SecretEnv, User, UserRole } from '../types'

const ROLE_TEXT: Record<UserRole, string> = {
  admin: 'Everything: users, API tokens, settings and every secret.',
  operator: 'Changes machines, images, modules and jobs and runs them. Secrets only where an environment grants it.',
  viewer: 'Looks at everything (no secret values) and reads job logs. Secrets only where an environment grants it.',
}
const when = (t: number | null) => (t ? new Date(t * 1000).toLocaleString() : 'never')

export default function Users({ section, minPassword = 8 }: { section?: string; minPassword?: number }) {
  useSection(section)
  const [tokens, setTokens] = useState(0)  // bumped when a token comes or goes: the machine groups offer it
  const me = useMe()
  const [users, setUsers] = useState<User[] | null>(null)
  const [envs, setEnvs] = useState<SecretEnv[]>([])
  const [error, setError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [resetFor, setResetFor] = useState<User | null>(null)

  const load = () => {
    api.users().then(setUsers).catch((e) => setError(e.message))
    api.secretEnvs().then(setEnvs).catch(() => {})
  }
  useEffect(() => { load() }, [])

  const update = async (u: User, body: Parameters<typeof api.updateUser>[1]) => {
    // another role takes effect at once and ends the sessions of that account
    if (body.role && !await ask(`Make ${u.name} ${body.role === 'admin' ? 'an admin' : `${body.role === 'operator' ? 'an' : 'a'} ${body.role}`}? ${ROLE_TEXT[body.role]} They are logged out everywhere and log in again with the new role.`, { action: 'Change the role' })) return
    setError(null)
    try {
      if (body.role) {
        // the question was about this account as it was shown: one deleted, made again or changed meanwhile is another
        const now = (await api.users()).find((x) => x.name === u.name)
        if (!now || now.created !== u.created || now.role !== u.role) { load(); throw new Error(`${u.name} changed while the question was open. Nothing was changed: look at the list again.`) }
      }
      await api.updateUser(u.name, body); saved(); load()
    } catch (e) { setError((e as Error).message) }
  }
  const remove = async (u: User) => {
    if (!await ask(`Delete the user ${u.name}? Their access to secret environments is removed too.`, { action: 'Delete', danger: true })) return
    try { await api.deleteUser(u.name); load() } catch (e) { setError((e as Error).message) }
  }
  /** The environments a user reaches through a grant to them or their role (admins reach all). */
  const reach = (u: User) => u.role === 'admin' ? null
    : envs.filter((e) => e.access?.some((g) => g.subject === `user:${u.name}` || g.subject === `role:${u.role}`))
      .map((e) => ({ env: e, level: e.access!.filter((g) => g.subject === `user:${u.name}` || g.subject === `role:${u.role}`).map((g) => g.level).sort().at(-1) }))

  return (
    <>
      <header className="page-head">
        <div>
          <h1>Users</h1>
          <p>Who can log in, and with which role. Access to secrets is set per environment under <a href="#/secrets">Secrets</a>.</p>
        </div>
        <button className="primary" onClick={() => setAdding(true)}><Icon name="plus" />Add user</button>
      </header>
      <ErrorBox error={error} />
      <div className="role-legend">
        {(['admin', 'operator', 'viewer'] as UserRole[]).map((r) => (
          <div key={r} className="role-card"><span className={`role-chip role-${r}`}>{r}</span><span className="muted small">{ROLE_TEXT[r]}</span></div>
        ))}
      </div>
      <div className="stack">
      <Card>
        {users === null ? <p className="muted">Loading…</p> : (
          <table className="table fold users-table">
            <thead><tr><th>User</th><th>Role</th><th>Secrets</th><th>Last login</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {users.map((u) => {
                const self = u.name === me?.name
                const r = reach(u)
                return (
                  <tr key={u.name} className={u.disabled ? 'muted-row' : ''}>
                    <td>
                      <div className="row gap center">
                        <Led tone={u.disabled ? 'off' : 'ok'} label={u.disabled ? 'disabled' : 'active'} />
                        <div>
                          <div><strong className="mono">{u.name}</strong>{u.owner && <Badge>owner</Badge>}{self && <Badge tone="ok">you</Badge>}{u.sso && <Badge title="Logs in through the login provider">provider</Badge>}</div>
                          {u.display_name && !u.owner && <div className="muted small">{u.display_name}</div>}
                        </div>
                      </div>
                    </td>
                    <td>
                      {u.owner ? <span className="role-chip role-admin">admin</span> : (
                        <select value={u.role} disabled={self || u.sso} title={u.sso ? 'Comes from the groups at the login provider' : undefined} onChange={(e) => update(u, { role: e.target.value as UserRole })} aria-label={`Role of ${u.name}`}>
                          <option value="admin">admin</option><option value="operator">operator</option><option value="viewer">viewer</option>
                        </select>
                      )}
                    </td>
                    <td className="small"><span className="fold-word muted">Secrets: </span>
                      {r === null ? <span className="muted">all environments</span>
                        : r.length === 0 ? <span className="muted">none</span>
                          : <div className="chips">{r.map(({ env, level }) => <span key={env.id} className={`chip env-chip env-${env.color}`}>{env.name}: {level}</span>)}</div>}
                    </td>
                    <td className="small muted"><span className="fold-word">last login </span>{when(u.last_login)}</td>
                    <td>
                      <div className="row gap" style={{ justifyContent: 'flex-end' }}>
                        {!u.owner && !u.sso && <button onClick={() => setResetFor(u)}>Set password</button>}
                        {!u.owner && !self && <button onClick={() => update(u, { disabled: !u.disabled })}>{u.disabled ? 'Enable' : 'Disable'}</button>}
                        {!u.owner && !self && <button className="danger" aria-label={`Delete ${u.name}`} onClick={() => remove(u)}><Icon name="trash" /></button>}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        <p className="muted small">The owner account <code>admin</code> is set with <code>proxer passwd</code> in the container. A new role, a new password or disabling logs that user out at once.</p>
      </Card>
      <TokensCard onChanged={() => setTokens((n) => n + 1)} />
      <LoginProvider onChanged={load} />
      <MachineGroups key={`${tokens} ${users?.map((u) => `${u.name}:${u.role}`).join()}`} />
      </div>
      {adding && <AddUser minPassword={minPassword} onClose={() => setAdding(false)} onDone={() => { setAdding(false); load() }} />}
      {resetFor && <ResetPassword user={resetFor} minPassword={minPassword} onClose={() => setResetFor(null)} />}
    </>
  )
}

function AddUser({ minPassword, onClose, onDone }: { minPassword: number; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState('')
  const [display, setDisplay] = useState('')
  const [role, setRole] = useState<UserRole>('operator')
  const [pw, setPw] = useState('')
  const [error, setError] = useState<string | null>(null)
  const save = async () => {
    setError(null)
    try { await api.createUser(name, pw, role, display); onDone() } catch (e) { setError((e as Error).message) }
  }
  const nameOk = /^[a-z][a-z0-9_]{1,31}$/.test(name)
  return (
    <Modal title="Add user" onClose={onClose}>
      <div className="form">
        <ErrorBox error={error} />
        <div className="row gap">
          <Field label="User name" hint={name && !nameOk ? '2 to 32 lowercase letters, digits and _, starting with a letter.' : 'Used to log in.'}>
            <input className="mono" autoFocus value={name} onChange={(e) => setName(e.target.value.toLowerCase())} />
          </Field>
          <Field label="Display name"><input value={display} onChange={(e) => setDisplay(e.target.value)} /></Field>
        </div>
        <Field label="Role" hint={ROLE_TEXT[role]}>
          <div className="segmented">
            {(['viewer', 'operator', 'admin'] as UserRole[]).map((r) => <button key={r} type="button" className={role === r ? 'active' : ''} onClick={() => setRole(r)}>{r}</button>)}
          </div>
        </Field>
        <Field label="Initial password" hint={`At least ${minPassword} characters. They can change it under Your account.`}>
          <input type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} />
        </Field>
        <div className="row gap" style={{ justifyContent: 'flex-end' }}>
          <button onClick={onClose}>Cancel</button>
          <button className="primary" disabled={!nameOk || pw.length < minPassword} onClick={save}>Create user</button>
        </div>
      </div>
    </Modal>
  )
}

function ResetPassword({ user, minPassword, onClose }: { user: User; minPassword: number; onClose: () => void }) {
  const [pw, setPw] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)
  const save = async () => {
    setError(null)
    try { await api.updateUser(user.name, { password: pw }); setDone(true) } catch (e) { setError((e as Error).message) }
  }
  return (
    <Modal title={`New password for ${user.name}`} onClose={onClose}>
      <div className="form">
        <ErrorBox error={error} />
        {done ? <p className="ok-text">Password set. {user.name} is logged out everywhere.</p> : (
          <Field label="New password" hint={`At least ${minPassword} characters.`}>
            <input type="password" autoComplete="new-password" autoFocus value={pw} onChange={(e) => setPw(e.target.value)} />
          </Field>
        )}
        <div className="row gap" style={{ justifyContent: 'flex-end' }}>
          <button onClick={onClose}>{done ? 'Close' : 'Cancel'}</button>
          {!done && <button className="primary" disabled={pw.length < minPassword} onClick={save}>Set password</button>}
        </div>
      </div>
    </Modal>
  )
}
