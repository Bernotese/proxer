import { useEffect, useState } from 'react'
import { ask } from './Confirm'
import { api } from '../api'
import type { OidcConfig, OidcStatus, UserRole } from '../types'
import { CopyCode } from './CopyCode'
import { Badge, Card, ErrorBox, Field, ListInput, Modal } from './ui'

const ROLES: UserRole[] = ['admin', 'operator', 'viewer']
const fresh = (): OidcConfig => ({
  enabled: true, name: 'single sign-on', issuer: '', client_id: 'proxer', public_url: window.location.origin,
  scopes: ['openid', 'profile', 'email', 'groups'], groups_claim: 'groups', roles: {}, session_hours: 12, ca: null,
})

/** Users › Login provider: sign in through an OpenID Connect provider (backend: oidc.py). */
export function LoginProvider({ onChanged }: { onChanged: () => void }) {
  const [status, setStatus] = useState<OidcStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  useEffect(() => { api.oidc().then(setStatus).catch((e) => setError((e as Error).message)) }, [])
  const config = status?.config
  const remove = async () => {
    if (!await ask('Remove the login provider? Its users are signed out and cannot log in any more. The local accounts keep working.', { action: 'Remove', danger: true })) return
    try { await api.deleteOidc(); setStatus(await api.oidc()); onChanged() } catch (e) { setError((e as Error).message) }
  }
  return (
    <Card title="Login provider" actions={status && (config
      ? <div className="row gap"><button onClick={() => setEditing(true)}>Edit</button><button className="danger" onClick={remove}>Remove</button></div>
      : <button onClick={() => setEditing(true)}>Set up</button>)}>
      <ErrorBox error={error} />
      {status && !config && <p className="muted small">Optional: let people sign in through an OpenID Connect provider such as Authelia, Authentik or Keycloak. Its groups decide the role. The accounts above keep their passwords.</p>}
      {config && (
        <dl className="machine-summary">
          <dt>Provider</dt><dd>{config.name} <Badge tone={config.enabled ? 'ok' : 'neutral'}>{config.enabled ? 'on' : 'off'}</Badge></dd>
          <dt>Issuer</dt><dd className="mono">{config.issuer}</dd>
          <dt>Redirect URI</dt><dd className="mono">{status.redirect_uri}</dd>
          {ROLES.filter((r) => config.roles[r]?.length).map((r) => [<dt key={r}>{r}</dt>, <dd key={`${r}-groups`}>{config.roles[r]!.join(', ')}</dd>])}
        </dl>
      )}
      {editing && status && <Editor status={status} onClose={() => setEditing(false)} onSaved={(s) => { setStatus(s); setEditing(false); onChanged() }} />}
    </Card>
  )
}

function Editor({ status, onClose, onSaved }: { status: OidcStatus; onClose: () => void; onSaved: (s: OidcStatus) => void }) {
  const [config, setConfig] = useState<OidcConfig>(() => status.config ?? fresh())
  const [secret, setSecret] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [test, setTest] = useState<{ ok: boolean; detail: string } | null>(null)
  const set = (change: Partial<OidcConfig>) => { setConfig((c) => ({ ...c, ...change })); setTest(null) }
  // left out while empty: the server keeps the stored one, for the same provider and client
  const body = () => (secret ? { ...config, client_secret: secret } : config)
  const act = async (fn: () => Promise<void>) => {
    setBusy(true); setError(null); setTest(null)
    try { await fn() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Modal title="Login provider" onClose={onClose}>
      <div className="form">
        <ErrorBox error={error} />
        <p className="muted small">Create a client for Proxer at the provider (authorization code flow with PKCE) with this redirect URI:</p>
        <CopyCode text={`${config.public_url.replace(/\/+$/, '')}/api/auth/oidc/callback`} />
        <Field label="Address of Proxer" hint="How browsers reach it."><input className="mono" value={config.public_url} onChange={(e) => set({ public_url: e.target.value })} /></Field>
        <Field label="Issuer" hint="The provider's address. Proxer reads <issuer>/.well-known/openid-configuration."><input className="mono" value={config.issuer} placeholder="https://auth.example.com" onChange={(e) => set({ issuer: e.target.value })} /></Field>
        <div className="row gap">
          <Field label="Client ID"><input className="mono" value={config.client_id} onChange={(e) => set({ client_id: e.target.value })} /></Field>
          <Field label="Client secret" hint={status.secret_set ? 'Empty keeps the stored one.' : undefined}>
            <input type="password" autoComplete="off" value={secret} placeholder={status.secret_set ? '••••••••' : ''} onChange={(e) => { setSecret(e.target.value); setTest(null) }} />
          </Field>
        </div>
        <Field label="Name" hint={`The button on the login page: "Sign in with ${config.name}".`}><input value={config.name} maxLength={40} onChange={(e) => set({ name: e.target.value })} /></Field>
        {ROLES.map((r) => (
          <Field key={r} label={`Groups with the role ${r}`} hint={r === 'viewer' ? 'Comma separated, spelled as at the provider. The highest role counts. Without one of these groups nobody gets in.' : undefined}>
            <ListInput value={config.roles[r] ?? []} onChange={(groups) => set({ roles: { ...config.roles, [r]: groups } })} />
          </Field>
        ))}
        <details>
          <summary>More</summary>
          <div className="form">
            <Field label="Claim with the groups" hint="A dot reaches into objects, e.g. realm_access.roles."><input className="mono" value={config.groups_claim} onChange={(e) => set({ groups_claim: e.target.value })} /></Field>
            <Field label="Scopes"><ListInput className="mono" value={config.scopes} onChange={(scopes) => set({ scopes })} /></Field>
            <Field label="Session length in hours" hint="1 to 12. A group taken away at the provider counts at the next login, at the latest after this time."><input type="number" min={1} max={12} value={config.session_hours} onChange={(e) => set({ session_hours: Number(e.target.value) })} /></Field>
            <Field label="CA certificate (PEM)" hint="Only when the provider's certificate comes from a private CA."><textarea className="mono" rows={4} value={config.ca ?? ''} onChange={(e) => set({ ca: e.target.value || null })} /></Field>
          </div>
        </details>
        <label className="check"><input type="checkbox" checked={config.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Offer it on the login page</label>
        {test && <p className={test.ok ? 'ok-text small' : 'bad-text small'} role="status">{test.ok ? `The provider answers. ${test.detail}` : test.detail}</p>}
        <div className="row gap" style={{ justifyContent: 'flex-end' }}>
          <button onClick={onClose}>Cancel</button>
          <button disabled={busy || !config.issuer} onClick={() => act(async () => setTest(await api.testOidc(body())))}>Test</button>
          <button className="primary" disabled={busy || !config.issuer} onClick={() => act(async () => onSaved(await api.saveOidc(body())))}>Save</button>
        </div>
      </div>
    </Modal>
  )
}
