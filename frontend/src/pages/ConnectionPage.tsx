import { useState, type ReactNode } from 'react'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { Card, Empty, ErrorBox, Led } from '../components/ui'
import { Icon } from '../components/icons'
import { useRole } from '../me'
import { go, takeFlash } from '../router'
import type { IntegrationDetail } from '../types'
import type { useConnections } from './connections'
import { connectionState } from './connections'
import { ago, when } from './jobUtils'

const ABOUT = { dns: ['dns'], proxy: ['proxy'], nas: ['space', 'nas'] }
type Action = 'dns-check' | 'dns-apply' | 'proxy-check' | 'proxy-apply' | 'nas-check' | 'nas-apply'

/**
 * A page that is about connections of one kind: DNS records, proxy hosts, NAS. One section per connection with
 * its state and its runs. `only`: the connection in the address, the others are left out.
 * `before`: what the page shows above the connections.
 */
export default function ConnectionPage({ title, intro, path, only, data, kind, empty, primary, help, before, children }: {
  title: string; intro: ReactNode; path: string; only?: string; data: ReturnType<typeof useConnections>; kind: 'dns' | 'proxy' | 'nas'
  empty: { title: string; text: string }; primary?: ReactNode; help: { check: string; apply: string }; before?: ReactNode; children: (d: IntegrationDetail) => ReactNode
}) {
  const { canWrite } = useRole()
  const [flash] = useState(takeFlash)
  const { list, error, setError } = data
  const shown = only ? (list ?? []).filter((d) => d.id === only) : list ?? []
  const run = async (action: Action, id: string) => {
    setError(null)
    try { const job = await api.startJob(action, id); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message) }
  }
  return (
    <>
      <header className="page-head">
        <div><h1>{title}</h1><p>{intro}</p></div>
        {canWrite && shown.length > 0 && primary}
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={ABOUT[kind]} />
      {flash && <p className="status-line" role="status"><Led tone="warn" /><span>{flash}</span></p>}
      {before}
      {list && list.length > 1 && (
        <div className="toolbar">
          <div className="segmented" role="group" aria-label="Connection">
            <button className={only ? '' : 'active'} aria-pressed={!only} onClick={() => go(`/${path}`)}>All</button>
            {list.map((d) => <button key={d.id} className={only === d.id ? 'active' : ''} aria-pressed={only === d.id} onClick={() => go(`/${path}/${encodeURIComponent(d.id)}`)}>{d.name || d.id}</button>)}
          </div>
        </div>
      )}
      {list && list.length === 0 && !error && (
        <Card><Empty title={empty.title} action={canWrite ? <button className="primary" onClick={() => go('/integrations/new')}><Icon name="plus" />Connect a service</button> : undefined}>{empty.text}</Empty></Card>
      )}
      {only && list && list.length > 0 && shown.length === 0 && <p className="muted">There is no such connection: <code>{only}</code>. <a href={`#/${path}`}>Show all</a></p>}
      {shown.map((d) => {
        const state = connectionState(d)
        return (
          <section key={d.id} className="net-conn" aria-label={d.name || d.id}>
            <header className="net-conn-head">
              <div>
                <h2><Led tone={state.tone} label={state.text} /> {d.name || d.id}</h2>
                <p className="muted small">{d.label}, <span className="mono">{d.endpoint}</span>{d.enabled && d.health && <>, <span className={state.tone === 'bad' || state.tone === 'warn' ? `${state.tone}-text` : undefined}>{state.text}</span>{state.why && `: ${state.why}`} <span title={when(d.health.checked)}>(asked {ago(d.health.checked)})</span></>}{!d.enabled && '. Disabled: runs leave it out.'}</p>
              </div>
              <div className="row gap wrap">
                {canWrite && d.enabled && <>
                  <button title={help.check} onClick={() => run(`${kind}-check`, d.id)}><Icon name="eye" />Check</button>
                  <button title={help.apply} onClick={() => run(`${kind}-apply`, d.id)}><Icon name="play" />Apply</button>
                </>}
                <a className="btn-link" href={`#/integrations/${encodeURIComponent(d.id)}`}>Connection</a>
              </div>
            </header>
            {children(d)}
          </section>
        )
      })}
    </>
  )
}
