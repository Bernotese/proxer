import { useCallback, useEffect, useState } from 'react'
import { AI_DOCS } from '../aiMode'
import { api } from '../api'
import type { AiState, SubnetOut } from '../types'
import DocsLink from './DocsLink'
import { Card, ErrorBox, Field, FormArea, Led, type Tone } from './ui'

const STATE: Record<AiState['state'], [Tone, string]> = {
  off: ['off', 'Off'], on: ['ok', 'On'], stopping: ['busy', 'Stopping'], starting: ['busy', 'Setting up'], ready: ['ok', 'Ready'], failed: ['bad', 'Does not answer'],
}

/**
 * Settings › AI mode: the switch of the chat. It works at once, apart from the Save of the page: on makes a container for the
 * model, or starts the one that is there, and a run installs the model on it.
 */
export default function AiCard({ admin, nodes, storages, defaults }: {
  admin: boolean; nodes: string[]; storages: string[]; defaults: { default_node: string; default_storage: string }
}) {
  const [ai, setAi] = useState<AiState | null>(null)
  const [subnets, setSubnets] = useState<SubnetOut[]>([])
  const [place, setPlace] = useState({ node: '', storage: '', subnet: '' })
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => api.ai().then(setAi).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { void load(); api.subnets().then((r) => setSubnets(r.subnets)).catch(() => {}) }, [load])
  const moving = ai?.state === 'starting' || ai?.state === 'stopping'
  useEffect(() => {
    if (!moving) return
    const t = window.setInterval(load, 3000)
    return () => window.clearInterval(t)
  }, [moving, load])

  const act = async (f: () => Promise<AiState>) => {
    setBusy(true); setError(null)
    try { setAi(await f()) } catch (e) { setError((e as Error).message) } finally {
      setBusy(false)
      api.aiSwitch().catch(() => {})  // the side bar listens
    }
  }
  const on = () => act(() => api.aiOn(Object.fromEntries(Object.entries(place).filter(([, v]) => v))))
  const state = ai && STATE[ai.state]
  const another = place.node && place.node !== defaults.default_node  // the list of storages is the one of the default node
  return (
    <Card id="s-ai" title="AI mode" actions={state && <span className="row gap center small"><Led tone={state[0]} /> {state[1]}</span>}>
      <p className="muted small">A chat with a small language model on your own Proxmox: ask about your machines, or change them in your own words. <DocsLink {...AI_DOCS} /></p>
      <ErrorBox error={error ?? (ai?.state === 'failed' ? ai.error : null)} />
      {ai && !ai.enabled && !ai.machine && <FormArea readOnly={!admin || busy}><div className="form">
        <div className="row gap">
          {nodes.length > 1 && <Field label="Node"><select value={place.node || defaults.default_node} onChange={(e) => setPlace({ ...place, node: e.target.value, storage: '' })}>{nodes.map((n) => <option key={n}>{n}</option>)}</select></Field>}
          {storages.length > 0 && !another && <Field label="Storage"><select value={place.storage || defaults.default_storage} onChange={(e) => setPlace({ ...place, storage: e.target.value })}>
            {!storages.includes(defaults.default_storage) && <option>{defaults.default_storage}</option>}{storages.map((n) => <option key={n}>{n}</option>)}</select></Field>}
          <Field label="Address"><select value={place.subnet} onChange={(e) => setPlace({ ...place, subnet: e.target.value })}>
            <option value="">DHCP</option>{subnets.map((n) => <option key={n.id} value={n.id}>Next free one in {n.name || n.id}</option>)}</select></Field>
        </div>
        <p className="muted small">Makes a container with 4 cores, 3 GB of memory and 10 GB of disk, and downloads 1.3 GB. The model leaves the memory after five minutes without a question.</p>
      </div></FormArea>}
      {ai && !ai.enabled && ai.machine && ai.state === 'off' && <p className="small">The container <a href={`#/vms/${encodeURIComponent(ai.machine)}`}>{ai.machine}</a> is still there, stopped. Delete it on its page to free its disk.</p>}
      {ai?.enabled && ai.machine && <p className="small">The model runs on <a href={`#/vms/${encodeURIComponent(ai.machine)}`}>{ai.machine}</a>.</p>}
      {ai && <div className="row gap center ai-actions">
        {admin && !ai.enabled && <button onClick={on} disabled={busy || moving}>{busy ? 'Switching on…' : 'Switch on'}</button>}
        {ai.state === 'ready' && <a className="btn-link" href="#/chat">Open the chat</a>}
        {admin && ai.state === 'failed' && <button onClick={on} disabled={busy}>Set up again</button>}
        {admin && ai.enabled && <button onClick={() => act(api.aiOff)} disabled={busy || moving}>Switch off</button>}
        {ai.run && (moving || ai.state === 'failed') && <a className="small" href={`#/jobs/${ai.run}`}>Open run</a>}
      </div>}
    </Card>
  )
}
