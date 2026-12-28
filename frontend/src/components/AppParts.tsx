import { Fragment } from 'react'
import { appBackup, appChecks, appHref, appState, waitingVersion, type ChainNode } from '../apps'
import { mergedHistory } from '../pages/dashboardUtils'
import { LastTest } from '../pages/RestoreTests'
import type { AppOut, AppSetOut, BackupOverview, RestoreTestBrief, ServiceMachine } from '../types'
import { ModIcon } from './looks'
import { History } from './ServiceChecks'
import { Badge, Led } from './ui'

/** The mark of an app. */
export function AppIcon({ set, size }: { set?: Pick<AppSetOut, 'id' | 'category' | 'icon'>; size?: number }) {
  return <ModIcon m={set ?? { category: '', icon: 'grid' }} size={size} />
}

/** Every app: does it answer, did it all day, where is it, and is it backed up. Used on the Apps page and on the overview. */
export function AppTable({ apps, offered = {}, sets, services, backups, tests }: { apps: AppOut[]; offered?: Record<string, string>; sets: AppSetOut[]; services: ServiceMachine[]; backups: BackupOverview | null; tests: RestoreTestBrief[] }) {
  // what needs a look comes first; a column that would stay empty is left out
  const rank = (a: AppOut) => ({ bad: 0, warn: 1 } as Record<string, number>)[appState(a).tone] ?? 2
  const shown = [...apps].sort((a, b) => rank(a) - rank(b))
  const backup = (a: AppOut) => appBackup(backups?.machines.find((b) => b.name === a.app.machine), backups)
  const saved = shown.some((a) => backup(a).text), tested = shown.some((a) => tests.some((t) => t.machine === a.app.machine))
  const checked = shown.some((a) => a.checks.length)
  return (
    <table className="table fold over-machines app-table">
      <thead><tr><th>App</th><th>Now</th>{checked && <th>Last 24 hours</th>}<th>Machine</th>{saved && <th>Backup</th>}{tested && <th>Restore test</th>}</tr></thead>
      <tbody>
        {shown.map((a) => {
          const s = appState(a), b = backup(a), update = a.update ?? (a.running ? offered[a.app.set] : null)
          return (
            <tr key={a.app.id}>
              <td className="fold-mid"><div className="over-who"><AppIcon set={sets.find((x) => x.id === a.app.set)} size={14} /><div>
                <a className="over-name" href={appHref(a.app.id)}>{a.name}</a>
                {a.url && <div className="sub-line"><a href={a.url} target="_blank" rel="noreferrer">{a.url.replace(/^https?:\/\//, '')}</a></div>}</div></div></td>
              <td className="fold-mid"><span className={`mrow-state ${s.tone}`} title={s.detail}><Led tone={s.tone} /><span>{s.text}</span></span>
                {(update || waitingVersion(a)) && <div className="chips"><Badge tone="warn">{update ? `version ${update} is there` : `${waitingVersion(a)} not installed`}</Badge></div>}</td>
              {checked && <td>{a.checks.length > 0 && <History rows={mergedHistory(appChecks(a, services))} />}</td>}
              <td><span className="fold-word muted small">on </span>{a.app.machine}</td>
              {saved && <td className="small">{b.text && <a className={b.tone ? `${b.tone}-text` : 'muted'} href="#/backups"><span className="fold-word">backup </span>{b.text.replace(/^backup /, '')}</a>}</td>}
              {tested && <td className="small"><span className="fold-word muted">restore test: </span><LastTest test={tests.find((t) => t.machine === a.app.machine)} /></td>}
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

/** How an app is connected, from its address to its backup. The line before a broken part is cut. */
export function Chain({ nodes }: { nodes: ChainNode[] }) {
  return (
    <ol className="chain" aria-label="How this app is connected" tabIndex={0}>
      {nodes.map((n, i) => (
        <Fragment key={`${n.kind}-${n.title}`}>
          {i > 0 && <li className={n.tone === 'bad' ? 'chain-wire cut' : 'chain-wire'} aria-hidden="true" />}
          <li className={n.tone === 'bad' ? 'chain-node bad' : 'chain-node'} title={n.hint || undefined}>
            <span className="chain-kind">{n.kind}</span>
            <strong>{n.href ? <a href={n.href}>{n.title}</a> : n.title}</strong>
            <span className={`mrow-state ${n.tone}`}><Led tone={n.tone} /><span>{n.text}</span></span>
          </li>
        </Fragment>
      ))}
    </ol>
  )
}
