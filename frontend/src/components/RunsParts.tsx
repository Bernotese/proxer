import type { ReactNode } from 'react'
import type { RunsBy, RunsFolder, RunsJob, RunsRecord } from '../types'
import { byOrigin, whenRuns } from '../whatRuns'
import { IconTile, type Look } from './looks'

/** Where an entry is written down, and so where to change it. */
export function By({ by, machine }: { by: RunsBy; machine?: string }) {
  switch (by.kind) {
    case 'job': return by.id ? <>job <a href={`#/jobs/def/${by.id}`}>{by.name}</a></> : <>a job for more machines</>
    case 'app': return by.id ? <>app <a href={`#/apps/${by.id}`}>{by.name}</a></> : <>an app on another machine</>
    case 'connection': return by.id ? <>connection <a href={`#/integrations/${by.id}`}>{by.name}</a></> : <>a connection</>
    case 'baseline': return <><a href="#/modules">baseline</a> of every machine</>
    default: return <>set on {machine ?? 'the machine'}</>
  }
}

export function Cell({ look, title, children }: { look: Look; title: string; children: ReactNode }) {
  return <div className="wr-cell"><h3><IconTile look={look} size={12} />{title}</h3>{children}</div>
}

export function Entries<T extends { by: RunsBy }>({ look, title, entries, machine, render }: { look: Look; title: string; entries: T[]; machine?: string; render: (e: T) => ReactNode }) {
  if (!entries.length) return null
  return (
    <Cell look={look} title={title}>
      {byOrigin(entries).map(({ by, list }) => (
        <div key={`${by.kind} ${by.id}`} className="wr-group">
          <ul>{list.map((e, i) => <li key={i}>{render(e)}</li>)}</ul>
          <p className="sub-line wrap"><By by={by} machine={machine} /></p>
        </div>
      ))}
    </Cell>
  )
}

export const Jobs = ({ jobs }: { jobs: RunsJob[] }) => <>{jobs.map((j, i) => <span key={j.id}>{i > 0 && ', '}<a href={`#/jobs/def/${j.id}`}>{j.name}</a> ({whenRuns(j)})</span>)}</>
export const RecordName = ({ d }: { d: RunsRecord }) => <><span className="mono">{d.name}</span>{d.type === 'CNAME' && <span className="muted small"> alias{d.value && ` of ${d.value}`}</span>}</>
export const Folder = ({ f }: { f: RunsFolder }) => <>
  <span className="mono">{f.path}</span>
  <span className="muted small"> {[{ nfs: 'NFS', smb: `SMB as ${f.share}`, folder: 'no share', volume: 'volume' }[f.kind], f.readonly && 'read-only', f.open_to.length > 0 && `for ${f.open_to.join(', ')}`].filter(Boolean).join(', ')}</span>
</>
