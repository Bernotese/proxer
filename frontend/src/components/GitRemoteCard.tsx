import { useCallback, useEffect, useState } from 'react'
import { ask } from './Confirm'
import { api } from '../api'
import GoodToKnow from './GoodToKnow'
import type { GitRemote, GitRemoteStatus } from '../types'
import { CopyCode } from './CopyCode'
import { remoteState, remoteUnsaved, remoteUrlProblem } from './gitRemote'
import { Card, ErrorBox, Field, FormArea, Led } from './ui'

const when = (at: number) => new Date(at * 1000).toLocaleString()

/**
 * Settings › Git remote: a private repository that receives every commit of the workspace. The address and the
 * branch are part of the settings form (saved with it); the key, the status and the actions have their own API.
 */
export function GitRemoteCard({ remote, onChange, admin, savedEpoch }: {
  remote: GitRemote; onChange: (r: GitRemote) => void; admin: boolean
  /** bumped after the settings were saved: the status is read again */
  savedEpoch: number
}) {
  const [st, setSt] = useState<GitRemoteStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [test, setTest] = useState<{ ok: boolean; message: string } | null>(null)
  const load = useCallback(() => api.gitRemote().then(setSt).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { load() }, [load, savedEpoch])
  // A push runs in the background after a save or a commit: look again while something is on its way.
  const moving = !!st && st.configured && (st.syncing || !!st.pending)
  useEffect(() => {
    if (!moving) return
    const t = window.setInterval(load, 4000)
    return () => window.clearInterval(t)
  }, [moving, load])

  const act = async (name: string, fn: () => Promise<GitRemoteStatus>) => {
    setBusy(name); setError(null); setTest(null)
    try { setSt(await fn()) } catch (e) { setError((e as Error).message); load() } finally { setBusy(null) }
  }
  const runTest = async () => {
    setBusy('test'); setError(null); setTest(null)
    try { const r = await api.testGitRemote(); setTest(r); setSt(r.status) } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  const newKey = async () => {
    if (st?.configured && !await ask('Create a new key? Pushes fail until the new public key is added to the repository as a deploy key. Remove the old one there.', { action: 'Create a new key', danger: true })) return
    void act('key', api.newGitRemoteKey)
  }
  const forget = async () => {
    if (!await ask('Forget the stored host key? The next contact trusts whatever host key the remote shows then. Do this only when you know why it changed.', { action: 'Forget the host key', danger: true })) return
    void act('forget', api.forgetGitRemoteHostKeys)
  }

  const problem = remoteUrlProblem(remote.url)
  const unsaved = !!st && remoteUnsaved(remote, st)
  const state = st ? remoteState(st) : null
  return (
    <Card id="s-git" title="Git remote" actions={state && <span className="row gap center small"><Led tone={state.tone} /> {state.label}</span>}>
      <GoodToKnow ids={['git_remote']} />
      <ErrorBox error={error} />
      <div className="form">
        <p className="muted small">
          Proxer can mirror the workspace in a private git repository (GitHub, GitLab, Gitea, Forgejo, a bare repository on a server):
          every commit is pushed there in the background. Proxer only pushes and never forces: nothing on the remote is overwritten.
          Secrets are not part of the workspace repository and are not pushed.
        </p>
        <div className="field">
          <span className="field-label">1. Add Proxer's public key to the repository</span>
          <span className="field-hint">As a deploy key <strong>with write access</strong>. The private half stays in the container and is used for nothing else.</span>
          {st && <div><CopyCode text={st.public_key} /></div>}
        </div>
        <FormArea readOnly={!admin}><div className="form">
          <div className="row gap">
            <Field label="2. SSH address of the repository" hint={problem ?? 'Empty = off. Use an empty repository, or a branch that nothing else writes to.'}>
              <input value={remote.url ?? ''} placeholder="git@github.com:owner/repo.git" spellCheck={false} autoCapitalize="off"
                aria-invalid={!!problem} onChange={(e) => onChange({ ...remote, url: e.target.value || null })} />
            </Field>
            <Field label="Branch" hint="On the remote">
              <input value={remote.branch} placeholder="main" spellCheck={false} onChange={(e) => onChange({ ...remote, branch: e.target.value })} />
            </Field>
          </div>
          {unsaved && <p className="muted small">Save the settings to use this address. The status and the buttons below belong to the saved one{st?.url ? <> (<code>{st.url}</code>)</> : ' (none yet)'}.</p>}
          {st?.configured && (
            <>
              <div className="row gap center">
                <button type="button" onClick={runTest} disabled={!!busy} title="Reaches the remote and signs in; sends nothing">{busy === 'test' ? 'Testing…' : 'Test connection'}</button>
                <button type="button" onClick={() => act('sync', api.syncGitRemote)} disabled={!!busy}>{busy === 'sync' ? 'Pushing…' : 'Sync now'}</button>
              </div>
              {test && <p className={test.ok ? 'ok-text small' : 'bad-text small'} role="status">{test.message}</p>}
            </>
          )}
        </div></FormArea>
        {st?.configured && (
          <div className="git-remote-status small">
            <div><span className="muted">Last push</span><span>{st.last_sync ? <>{when(st.last_sync.at)} · commit <code>{st.last_sync.commit.slice(0, 10)}</code></> : 'none yet'}</span></div>
            <div><span className="muted">Not pushed yet</span><span>{st.pending ? `${st.pending} commit${st.pending === 1 ? '' : 's'}` : 'nothing'}{st.syncing ? ' · pushing…' : ''}</span></div>
            {st.last_error && <div><span className="muted">Last error</span><span className="bad-text">{when(st.last_error.at)}: {st.last_error.message}</span></div>}
            <div><span className="muted">Host key</span><span>
              {st.host_keys.length
                ? st.host_keys.map((k) => <span key={`${k.host}${k.type}`} className="git-remote-hostkey"><code>{k.host}</code> {k.type} <code className="break">{k.fingerprint}</code></span>)
                : 'none stored yet: the first contact stores the one the remote shows'}
            </span></div>
          </div>
        )}
        {st?.host_keys.length ? <p className="muted small">Compare the fingerprint with the one your git server publishes. If the remote shows another host key later, Proxer stops pushing until you forget the stored one.</p> : null}
        {admin && st && (
          <div className="row gap center">
            <button type="button" onClick={newKey} disabled={!!busy}>{busy === 'key' ? 'Creating…' : 'New key'}</button>
            {st.host_keys.length > 0 && <button type="button" onClick={forget} disabled={!!busy}>Forget host key</button>}
          </div>
        )}
      </div>
    </Card>
  )
}
