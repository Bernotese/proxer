/** The apps another system deploys (deployz), as it said last: on the page of its connection. */
import { stateText } from '../labmap'
import { Badge, Card, Empty, Led } from '../components/ui'
import type { DeployedApp, IntegrationOut } from '../types'
import { ago, when } from './jobUtils'

function Deployment({ a }: { a: DeployedApp }) {
  const d = a.deployment, at = d && (d.finished ?? d.started)
  if (!d) return <span className="muted">none yet</span>
  const words = d.status === 'succeeded' ? '' : d.status === 'failed' ? 'failed ' : d.status === 'queued' ? 'waits ' : 'running '
  return <span title={at ? when(at) : undefined} className={d.status === 'failed' ? 'bad-text' : undefined}>{words}{d.status === 'failed' && d.version && <span className="mono">{d.version} </span>}{at && ago(at)}</span>
}

export function DeployedApps({ d }: { d: Pick<IntegrationOut, 'name' | 'label' | 'enabled' | 'deployed'> }) {
  const got = d.deployed
  if (!got) return d.enabled ? <Card title="Apps"><p className="muted" role="status">Proxer has not read them yet.</p></Card> : null
  return (
    <Card title="Apps">
      {got.message && <p className="warn-text">{d.label} says: {got.message}</p>}
      {!got.items.length ? <Empty title="No apps">{d.label} {got.version} shows none to this token.</Empty> : (
        <table className="table fold">
          <thead><tr><th>App</th><th>Environment</th><th>State</th><th>Version</th><th>Last deployment</th><th></th></tr></thead>
          <tbody>
            {got.items.map((a) => (
              <tr key={a.id}>
                <td>{a.url ? <a href={a.url} target="_blank" rel="noreferrer"><strong>{a.name}</strong></a> : <strong>{a.name}</strong>}{a.description && <div className="muted small">{a.description}</div>}</td>
                <td>{a.group || '—'}</td>
                <td><span className="row gap center"><Led tone={a.state.state} />{stateText(a.state, got.checked)}</span>{a.state.detail && <div className="muted small">{a.state.detail}</div>}</td>
                <td><span className="mono">{a.version || '—'}</span>{a.update && <> <Badge tone="warn">{a.update === true ? 'a newer one' : a.update} ready</Badge></>}</td>
                <td className="small"><span className="fold-word muted">deployed </span><Deployment a={a} /></td>
                <td className="nowrap">{a.manage_url && <a href={a.manage_url} target="_blank" rel="noreferrer">Open in {d.label}</a>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="muted small">Read {ago(got.checked)}. They are on the <a href="#/dashboard">dashboard</a>, too.</p>
    </Card>
  )
}
