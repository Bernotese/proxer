import { useState } from 'react'
import { api } from '../api'
import { itemType, planText, storeState, useOnePassword } from '../onepassword'
import { stampOf } from '../time'
import type { OnePasswordLook, OnePasswordStatus, OnePasswordVault } from '../types'
import { ask } from './Confirm'
import DocsLink from './DocsLink'
import { saved } from './Saved'
import { Card, ErrorBox, Field, Led } from './ui'

/** The switch that decides which of the two vaults something is in. Saved the moment it is chosen. */
export function AgentsMayRead({ kind, id, on, what, onSaved }: { kind: 'secret' | 'owner'; id: string; on: boolean; what: string; onSaved: (s: OnePasswordStatus) => void }) {
  const [error, setError] = useState<string | null>(null)
  const change = async (to: boolean) => {
    if (!to && !await ask(`Take ${what} away from agents? An agent may know the value already. Set a new one if it must not.`, { action: 'Take away' })) return
    setError(null)
    try { onSaved(await api.shareSecrets(kind, id, to)); saved() } catch (e) { setError((e as Error).message) }
  }
  return (
    <div>
      <label className="check"><input type="checkbox" checked={on} onChange={(e) => void change(e.target.checked)} /> Agents may read {what}</label>
      <ErrorBox error={error} />
    </div>
  )
}

/** The same for everything a machine or an app has, where two vaults are in use; nothing otherwise. */
export function AgentSecrets({ owner, what, card }: { owner: string; what: string; card?: boolean }) {
  const [status, setStatus] = useOnePassword()
  if (status?.mode !== 'two') return null
  const box = <AgentsMayRead kind="owner" id={owner} on={!!status.sharing.owners[owner]} what={what} onSaved={setStatus} />
  return card ? <Card title="Secrets">{box}</Card> : box
}

/** Secrets › 1Password: switch it on, the state, and what needs a decision. */
export function OnePasswordCard({ status, onStatus }: { status: OnePasswordStatus; onStatus: (s: OnePasswordStatus) => void }) {
  const [setup, setSetup] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const act = async (name: string, fn: () => Promise<OnePasswordStatus>) => {
    setBusy(name); setError(null)
    try { onStatus(await fn()) } catch (e) { setError((e as Error).message); api.onepassword().then(onStatus).catch(() => {}) } finally { setBusy(null) }
  }
  const off = async () => {
    if (!await ask('Switch 1Password off? Proxer keeps every secret in its own encrypted store again. The items in 1Password stay, but are not updated any more.', { action: 'Switch off', danger: true })) return
    void act('off', api.leaveOnePassword)
  }
  const drop = async (name: string) => {
    if (!await ask(`Delete the secret "${name}" in Proxer too? Runs that need it will fail.`, { action: 'Delete', danger: true })) return
    void act(name, () => api.resolveOnePassword(name, 'delete'))
  }
  const state = storeState(status)
  return (
    <div className="stack">
      <Card title="1Password" actions={<span className="row gap center small"><Led tone={state.tone} /> {state.label}</span>}>
        <div className="stack tight">
          <p className="muted small">Keeps all secrets in a vault of your 1Password account. Proxer works with an encrypted copy, so runs go on when 1Password cannot be reached. <DocsLink to="secrets" /></p>
          <ErrorBox error={error} />
          {!status.on && !setup && <div><button className="primary" onClick={() => setSetup(true)}>Set up</button></div>}
          {status.on && (
            <>
              <div className="git-remote-status small">
                <div><span className="muted">{status.mode === 'two' ? 'Not for agents' : 'Vault'}</span><span>{status.vault?.title}</span></div>
                {status.shared && <div><span className="muted">Agents may read</span><span>{status.shared.title}</span></div>}
                <div><span className="muted">Last look</span><span>{status.last_sync ? stampOf(status.last_sync) : 'none yet'}</span></div>
                <div><span className="muted">Not written yet</span><span>{status.pending || 'nothing'}{status.syncing ? ' · on its way…' : ''}</span></div>
                {!!status.waiting_deletes && <div><span className="muted">Old items to remove</span><span>{status.waiting_deletes}</span></div>}
                {status.last_error && <div><span className="muted">Last error</span><span className="bad-text">{stampOf(status.last_error.at)}: {status.last_error.message}</span></div>}
              </div>
              <div className="row gap center wrap">
                <button disabled={!!busy} onClick={() => act('sync', api.syncOnePassword)}>{busy === 'sync' ? 'Syncing…' : 'Sync now'}</button>
                <button disabled={!!busy} onClick={() => setSetup(true)}>Change token or vaults</button>
                <button className="danger" disabled={!!busy} onClick={off}>Switch off</button>
              </div>
            </>
          )}
        </div>
      </Card>
      {setup && <Setup status={status} onClose={() => setSetup(false)} onDone={(s) => { setSetup(false); onStatus(s) }} />}
      {status.on && <Looks status={status} onStatus={onStatus} />}
      {!!status.missing?.length && (
        <Card title="Gone in 1Password">
          <p className="muted small">Somebody deleted, archived or moved these items there. Proxer still has the secrets.</p>
          <ul className="plain-list">{status.missing.map((n) => (
            <li key={n} className="row gap center wrap"><a className="mono grow" href={`#/secrets/${n}`}>{n}</a>
              <button disabled={!!busy} onClick={() => act(n, () => api.resolveOnePassword(n, 'restore'))}>Put back</button>
              <button className="danger" disabled={!!busy} onClick={() => void drop(n)}>Delete here too</button></li>
          ))}</ul>
        </Card>
      )}
      {!!status.failed?.length && (
        <Card title="Only in Proxer">
          <p className="muted small">1Password did not take these. Proxer has the values, so runs go on. <b>Sync now</b> tries again at once.</p>
          <ul className="plain-list">{status.failed.map((f) => <li key={f.name}><a className="mono" href={`#/secrets/${f.name}`}>{f.name}</a> <span className="muted small">{f.why}</span></li>)}</ul>
        </Card>
      )}
      {!!status.leftover?.length && (
        <Card title="Old items still in 1Password">
          <p className="muted small">Not used any more, but 1Password did not let Proxer remove them. Delete them there, or try again with <b>Sync now</b>.</p>
          <ul className="plain-list">{status.leftover.map((i, n) => <li key={n}>{i.title} <span className="muted small">in {i.vault}: {i.why}</span></li>)}</ul>
        </Card>
      )}
      {!!status.ignored?.length && (
        <Card title="Items Proxer does not use">
          <ul className="plain-list">{status.ignored.map((i) => <li key={`${i.vault}/${i.title}`}>{i.title} <span className="muted small">in {i.vault}: {i.why}</span></li>)}</ul>
        </Card>
      )}
    </div>
  )
}

/** Titles and types of the items in 1Password: what would change, and the choice. Nothing changes without it. */
function Looks({ status, onStatus }: { status: OnePasswordStatus; onStatus: (s: OnePasswordStatus) => void }) {
  const [rows, setRows] = useState<OnePasswordLook[] | null>(null)
  const [off, setOff] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const act = async (fn: () => Promise<void>) => {
    setBusy(true); setError(null)
    try { await fn() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const old = status.tidy?.old ?? 0, waiting = status.tidy?.waiting ?? 0
  const chosen = rows?.filter((r) => !off.has(r.name)) ?? []
  const fresh = chosen.filter((r) => r.new_item).length
  const toggle = (name: string) => setOff((s) => { const n = new Set(s); if (!n.delete(name)) n.add(name); return n })
  return (
    <Card title="Names and types in 1Password">
      <div className="stack tight">
        <ErrorBox error={error} />
        {waiting > 0 ? <p className="small">{waiting === 1 ? 'One item is' : `${waiting} items are`} being changed. You can leave this page.</p> : !rows && <>
          <p className="small">{old > 0
            ? `${old === 1 ? 'One item still has' : `${old} items still have`} the internal name of the secret as the title. Proxer can give them clear names, the fitting type, and the user name and address where it knows them.`
            : 'New items get a clear name and the fitting type by themselves. Check whether older ones could say more, for example after you connected a service.'}</p>
          <div><button className={old > 0 ? 'primary' : ''} disabled={busy} onClick={() => act(async () => { setOff(new Set()); setRows((await api.onePasswordLooks()).items) })}>{busy ? 'Looking…' : 'Show what would change'}</button></div>
        </>}
        {!waiting && rows?.length === 0 && <p className="small">All items are as they should be.</p>}
        {!waiting && !!rows?.length && <>
          <table className="table fold">
            <thead><tr>
              <th><input type="checkbox" aria-label="All items" checked={chosen.length === rows.length} onChange={(e) => setOff(e.target.checked ? new Set() : new Set(rows.map((r) => r.name)))} /></th>
              <th>Now</th><th>Then</th><th>Filled in</th>
            </tr></thead>
            <tbody>{rows.map((r) => (
              <tr key={r.name}>
                <td><input type="checkbox" aria-label={r.name} checked={!off.has(r.name)} onChange={() => toggle(r.name)} /></td>
                <td>{r.title}<div className="muted small">{itemType(r.type)}</div></td>
                <td><strong>{r.new_title}</strong><div className="muted small">{itemType(r.new_type)}{r.new_item ? ' · new item' : ''}</div>{r.note && <div className="small">{r.note}</div>}</td>
                <td className="small">{r.fields.length ? r.fields.map((f) => <div key={f.label}><span className="muted">{f.label}</span> {f.value}</div>) : <span className="muted">nothing</span>}</td>
              </tr>
            ))}</tbody>
          </table>
          <p className="small">{fresh > 0 && '1Password cannot change the type of an item. Where it says “new item”, Proxer makes one, compares the values, and then moves the old one to the archive. '}If something other than Proxer reads an item by its title (<span className="mono">op://…</span>), it needs the new one. <DocsLink to="secrets" /></p>
          <div className="row gap">
            <button className="primary" disabled={busy || !chosen.length} onClick={() => act(async () => { onStatus(await api.tidyOnePassword(chosen.map((r) => r.name))); setRows(null) })}>{busy ? 'Starting…' : `Change ${chosen.length} item${chosen.length === 1 ? '' : 's'}`}</button>
            <button disabled={busy} onClick={() => setRows(null)}>Cancel</button>
          </div>
        </>}
        {!!status.tidy?.failed.length && <>
          <p className="small">Not changed:</p>
          <ul className="plain-list">{status.tidy.failed.map((f) => <li key={f.name}><a className="mono" href={`#/secrets/${f.name}`}>{f.name}</a> <span className="muted small">{f.why}</span></li>)}</ul>
        </>}
      </div>
    </Card>
  )
}

function Setup({ status, onClose, onDone }: { status: OnePasswordStatus; onClose: () => void; onDone: (s: OnePasswordStatus) => void }) {
  const [token, setToken] = useState('')
  const [vaults, setVaults] = useState<OnePasswordVault[] | null>(null)
  const [two, setTwo] = useState(status.mode === 'two')
  const [vault, setVault] = useState(status.vault?.id ?? '')
  const [shared, setShared] = useState(status.shared?.id ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const act = async (fn: () => Promise<void>) => {
    setBusy(true); setError(null)
    try { await fn() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const look = () => act(async () => {
    const r = await api.checkOnePassword(token.trim() || null)
    setVaults(r.vaults)
    const known = (id: string) => r.vaults.some((v) => v.id === id)
    if (!known(vault)) setVault(r.vaults.length === 1 ? r.vaults[0].id : '')
    if (!known(shared)) setShared('')
  })
  const main = vaults?.find((v) => v.id === vault), other = two ? vaults?.find((v) => v.id === shared) : undefined
  const ready = !!main && (!two || (!!other && other !== main))
  const pick = (label: string, hint: string, value: string, set: (v: string) => void, not?: string) => (
    <Field label={label} hint={hint}>
      <select value={value} onChange={(e) => set(e.target.value)}>
        <option value="">Choose a vault…</option>
        {vaults?.filter((v) => v.id !== not).map((v) => <option key={v.id} value={v.id}>{v.title} ({v.items === 0 ? 'empty' : `${v.items} item${v.items === 1 ? '' : 's'}`})</option>)}
      </select>
    </Field>
  )
  return (
    <Card title={status.on ? 'Change token or vaults' : 'Set up 1Password'}>
      <div className="form">
        <ErrorBox error={error} />
        {!vaults && <>
          <div className="small">
            <p>In 1Password, before you go on:</p>
            <ol>
              <li>Create a vault that is only for Proxer, or two if agents should read some of the secrets.</li>
              <li>Create a <a href="https://developer.1password.com/docs/service-accounts/get-started/" target="_blank" rel="noreferrer">service account</a> with the rights to read and write in these vaults. They cannot be changed afterwards.</li>
            </ol>
          </div>
          <Field label="Token of the service account" hint={status.on ? 'Leave empty to keep the stored one.' : 'Starts with ops_. Stored encrypted.'}>
            <input className="mono" type="password" autoComplete="new-password" spellCheck={false} value={token} onChange={(e) => setToken(e.target.value)} />
          </Field>
        </>}
        {vaults?.length === 0 && <p className="warn-text">This service account reaches no vault. Create one that does.</p>}
        {!!vaults?.length && <>
          <div className="choices" role="radiogroup" aria-label="Number of vaults">
            <label className="check"><input type="radio" name="op-mode" checked={!two} onChange={() => setTwo(false)} /> <span><strong>One vault.</strong> Access stays as it is: the environments say who may read what, and a token with the scope admin reads everything.</span></label>
            <label className="check"><input type="radio" name="op-mode" checked={two} onChange={() => setTwo(true)} /> <span><strong>Two vaults.</strong> Agents (API tokens) read one of them. In the other they can create secrets and give them new values, but never read them, whatever their scope.</span></label>
          </div>
          {pick(two ? 'Vault agents cannot read' : 'Vault', two ? 'Everything starts here.' : 'All secrets go here.', vault, setVault, two ? shared : undefined)}
          {two && pick('Vault agents may read', 'You choose what goes here: for a secret, an app, a machine or an environment.', shared, setShared, vault)}
          {two && <p className="small"><strong>What this does not do:</strong> an agent that may change machines can still find a password in the files of a machine where it is in use.</p>}
          {ready && <div className="small">{planText(status, main, other ?? null).map((t) => <p key={t}>{t}</p>)}</div>}
        </>}
        <div className="row gap">
          {!vaults ? <button className="primary" disabled={busy || (!token.trim() && !status.on)} onClick={look}>{busy ? 'Connecting…' : 'Connect'}</button>
            : <button className="primary" disabled={busy || !ready} onClick={() => act(async () => onDone(await api.connectOnePassword({ token: token.trim() || null, vault, shared: two ? shared : null })))}>{busy ? 'Trying the vaults…' : status.on ? 'Use these' : 'Move the secrets to 1Password'}</button>}
          {vaults && <button disabled={busy} onClick={() => setVaults(null)}>Back</button>}
          <button disabled={busy} onClick={onClose}>Cancel</button>
        </div>
      </div>
    </Card>
  )
}
