import { Fragment } from 'react'
import TodoList, { NoValue } from './Todo'
import { appTodos } from '../todo'
import { backupCell } from '../pages/machineItems'
import { appBackup, appChecks, appHref, appLook, type ChainNode } from '../apps'
import { appStateOf, stateLook, useStates } from '../states'
import { mergedHistory } from '../pages/dashboardUtils'
import { LastTest } from '../pages/RestoreTests'
import type { AppState, AppOut, AppSetOut, BackupOverview, RestoreTestBrief, ServiceMachine } from '../types'
import { ModIcon } from './looks'
import { History } from './ServiceChecks'
import { Led } from './ui'

/** The mark of an app. */
export function AppIcon({ set, size }: { set?: Pick<AppSetOut, 'id' | 'category' | 'icon'>; size?: number }) {
  return <ModIcon m={set ?? { category: '', icon: 'grid' }} size={size} />
}

/** Every app: does it answer, did it all day, where is it, and is it backed up. Used on the Apps page and on the overview. */
export function AppTable({ apps, offered = {}, sets, services, backups, tests }: { apps: AppOut[]; offered?: Record<string, string>; sets: AppSetOut[]; services: ServiceMachine[]; backups: BackupOverview | null; tests: RestoreTestBrief[] }) {
  // what needs a look comes first; a column that would stay empty is left out
  const states = useStates()
  const look = (a: AppOut) => appLook(a, appStateOf(states, a.app.id))
  const rank = (a: AppOut) => ({ bad: 0, warn: 1 } as Record<string, number>)[look(a).tone] ?? 2
  const shown = [...apps].sort((a, b) => rank(a) - rank(b))
  const backup = (a: AppOut) => appBackup(backups?.machines.find((b) => b.name === a.app.machine), backups)
  const saved = shown.some((a) => backup(a).text), tested = shown.some((a) => tests.some((t) => t.machine === a.app.machine))
  const checked = shown.some((a) => a.checks.length)
  const todos = (a: AppOut) => appTodos(a, appStateOf(states, a.app.id), a.running ? offered[a.app.set] : null)
  const todo = shown.some((a) => todos(a).length)
  return (
    <table className="table fold over-machines app-table">
      <thead><tr><th>App</th><th>Now</th>{checked && <th>Last 24 hours</th>}<th>Machine</th>{saved && <th>Backup</th>}{tested && <th>Restore test</th>}{todo && <th>To do</th>}</tr></thead>
      <tbody>
        {shown.map((a) => {
          const own = appStateOf(states, a.app.id), s = look(a), b = backupCell(backups?.machines.find((m) => m.name === a.app.machine), backups)
          return (
            <tr key={a.app.id}>
              <td className="fold-mid"><div className="over-who"><AppIcon set={sets.find((x) => x.id === a.app.set)} size={14} /><div>
                <a className="over-name" href={appHref(a.app.id)}>{a.name}</a>
                {a.url && <div className="sub-line"><a href={a.url} target="_blank" rel="noreferrer">{a.url.replace(/^https?:\/\//, '')}</a></div>}</div></div></td>
              <td className="fold-mid"><AppNow s={s} own={own} /></td>
              {checked && <td>{a.checks.length > 0 ? <History rows={mergedHistory(appChecks(a, services))} /> : <NoValue why="None of its modules has a service check">no checks</NoValue>}</td>}
              <td><span className="fold-word muted small">on </span>{a.app.machine}</td>
              {saved && <td className="small"><BackupLink b={b} /></td>}
              {tested && <td className="small"><span className="fold-word muted">restore test: </span><LastTest test={tests.find((t) => t.machine === a.app.machine)} /></td>}
              {todo && <td><TodoList items={todos(a)} empty /></td>}
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

/** The last backup of a machine in a table, as a link to the page Backups. */
export const BackupLink = ({ b }: { b: ReturnType<typeof backupCell> }) => b.none
  ? <NoValue why={b.why}><span className="fold-word">backup </span>{b.text}</NoValue>
  : <a className={b.tone ? `${b.tone}-text` : 'muted'} href="#/backups"><span className="fold-word">backup </span>{b.text.replace(/^backup /, '')}</a>

/** How an app is, in one line: whether it answers. What is still to be done about it stands above that, when there is something. */
export function AppNow({ s, own, reason }: { s: ReturnType<typeof appLook>; own?: AppState; reason?: boolean }) {
  // "Ready" says nothing beside whether it answers, and it would contradict an app that does not
  const tone = s.sub && own ? stateLook(own).tone : s.tone
  const quiet = !!s.sub && own?.state === 'ready' && !own.busy && (s.sub.tone === 'bad' || s.sub.tone === 'ok')
  return (
    <>
      {!quiet && <span className={`mrow-state ${tone}`} title={s.detail}><Led tone={tone} /><span>{s.text}</span></span>}
      {reason && s.detail && own && !own.busy && <span className="sub-line state-why" title={s.detail}>{s.detail}{own.run && <> <a className="text-link" href={`#/jobs/${own.run}`}>see the run</a></>}</span>}
      {s.sub && <span className={`mrow-state ${s.sub.tone}`} title={s.sub.detail}><Led tone={s.sub.tone} /><span>{s.sub.text}</span></span>}
    </>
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
