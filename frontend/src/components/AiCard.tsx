import { useCallback, useEffect, useState } from 'react'
import { AI_DOCS } from '../aiMode'
import { api } from '../api'
import type { AiState } from '../types'
import DocsLink from './DocsLink'
import { Card, ErrorBox, Led, type Tone } from './ui'

const STATE: Record<AiState['state'], [Tone, string]> = {
  off: ['off', 'Off'], on: ['ok', 'On'], stopping: ['busy', 'Stopping'], starting: ['busy', 'Setting up'], ready: ['ok', 'Ready'], failed: ['bad', 'Does not answer'],
}
const Machine = ({ name }: { name: string }) => <a href={`#/vms/${encodeURIComponent(name)}`}>{name}</a>

/**
 * Settings › AI mode: the switch of the chat. It works at once, apart from the Save of the page, and there is nothing to choose: the
 * model is loaded into Proxer's own container.
 */
export default function AiCard({ admin }: { admin: boolean }) {
  const [ai, setAi] = useState<AiState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => api.ai().then(setAi).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { void load() }, [load])
  const moving = ai?.state === 'starting' || ai?.state === 'stopping'
  const often = moving || !!ai?.blocked  // somebody gives the container more memory meanwhile
  useEffect(() => {
    if (!often) return
    const t = window.setInterval(load, 3000)
    return () => window.clearInterval(t)
  }, [often, load])

  const act = async (f: () => Promise<AiState>) => {
    setBusy(true); setError(null)
    try { setAi(await f()) } catch (e) { setError((e as Error).message) } finally {
      setBusy(false)
      api.aiSwitch().catch(() => {})  // the side bar listens
    }
  }
  const state = ai && STATE[ai.state]
  const blocked = ai?.blocked, slow = admin ? ai?.slow : null
  return (
    <Card id="s-ai" title="AI mode" actions={state && <span className="row gap center small"><Led tone={state[0]} /> {state[1]}</span>}>
      <p className="muted small">A chat with a small language model in Proxer's own container: ask about your machines, or change them in your own words. <DocsLink {...AI_DOCS} /></p>
      <ErrorBox error={error ?? (ai?.state === 'failed' && !blocked ? ai.error : null)} />
      {ai && !ai.enabled && !blocked && <p className="muted small">Downloads 1.3 GB. The model leaves the memory after five minutes without a question.</p>}
      {ai?.enabled && !ai.machine && <label className="check small">
        <input type="checkbox" checked={ai.keep_loaded} disabled={!admin || busy || moving} onChange={(e) => { const keep = e.target.checked; void act(() => api.aiKeep(keep)) }} />
        Keep the model in memory. It takes 1.7 GB all the time, and the first answer does not wait for it.
      </label>}
      {slow && <div className="small ai-blocked"><p>{slow.text}</p><pre className="code">{slow.command}</pre></div>}
      {blocked && <div className="small ai-blocked"><p>{blocked.text}</p>{blocked.command && <pre className="code">{blocked.command}</pre>}</div>}
      {ai?.step && <p className="small" role="status">{ai.step}</p>}
      {ai?.enabled && ai.machine && <p className="small">The model still runs on the container <Machine name={ai.machine} />. It can move into Proxer's own; that container is then stopped.</p>}
      {ai && (ai.old_machine || (!ai.enabled && ai.machine)) && <p className="small">The container <Machine name={(ai.old_machine || ai.machine)!} /> is not needed any more. Delete it on its page.</p>}
      {ai && <div className="row gap center ai-actions">
        {admin && !ai.enabled && <button onClick={() => act(api.aiOn)} disabled={busy || moving || !!blocked}>{busy ? 'Switching on…' : 'Switch on'}</button>}
        {ai.state === 'ready' && <a className="btn-link" href="#/chat">Open the chat</a>}
        {admin && ai.enabled && ai.machine && <button onClick={() => act(api.aiOn)} disabled={busy}>Move into Proxer</button>}
        {admin && ai.state === 'failed' && !ai.machine && <button onClick={() => act(api.aiOn)} disabled={busy || !!blocked}>Try again</button>}
        {admin && ai.enabled && <button onClick={() => act(api.aiOff)} disabled={busy}>Switch off</button>}
        {ai.run && ai.state === 'stopping' && <a className="small" href={`#/jobs/${ai.run}`}>Open run</a>}
      </div>}
    </Card>
  )
}
