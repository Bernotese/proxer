import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import { Icon } from '../components/icons'
import { IconTile, KIND_LOOK, type Look } from '../components/looks'
import { ErrorBox, PageSkeleton } from '../components/ui'
import { machineHref } from '../machines'
import { useRole } from '../me'
import { moduleLabel } from '../modules'
import type { BackupOverview, RunsBy, RunsFolder, RunsJob, RunsMachine, WhatRuns as Report } from '../types'
import { describeCron } from './jobUtils'
import { backupText } from './machineItems'

const LOOK: Record<'apps' | 'modules' | 'dns' | 'proxy' | 'nas' | 'backup' | 'jobs', Look> = {
  apps: ['grid', 'pink'], modules: ['modules', 'blue'], dns: ['globe', 'purple'], proxy: ['router', 'purple'], nas: ['database', 'coral'], backup: ['disc', 'coral'], jobs: ['jobs', 'pink'],
}
const KIND = { vm: 'Virtual machine', container: 'Container', host: 'Physical host' }
const SOFTWARE = ['configure', 'deploy']

/** Where an entry is written down, and so where to change it. */
function By({ by, machine }: { by: RunsBy; machine?: string }) {
  switch (by.kind) {
    case 'job': return by.id ? <>job <a href={`#/jobs/def/${by.id}`}>{by.name}</a></> : <>a job for more machines</>
    case 'app': return by.id ? <>app <a href={`#/apps/${by.id}`}>{by.name}</a></> : <>an app on another machine</>
    case 'connection': return by.id ? <>connection <a href={`#/integrations/${by.id}`}>{by.name}</a></> : <>a connection</>
    case 'baseline': return <><a href="#/modules">baseline</a> of every machine</>
    default: return <>set on {machine ?? 'the machine'}</>
  }
}

/** Entries with the same origin together, so that it is said once. */
function byOrigin<T extends { by: RunsBy }>(entries: T[]): { by: RunsBy; list: T[] }[] {
  const groups = new Map<string, { by: RunsBy; list: T[] }>()
  for (const e of entries) {
    const key = `${e.by.kind} ${e.by.id}`
    const g = groups.get(key)
    if (g) g.list.push(e); else groups.set(key, { by: e.by, list: [e] })
  }
  return [...groups.values()]
}

function Cell({ look, title, children }: { look: Look; title: string; children: ReactNode }) {
  return <div className="wr-cell"><h3><IconTile look={look} size={12} />{title}</h3>{children}</div>
}

function Entries<T extends { by: RunsBy }>({ look, title, entries, machine, render }: { look: Look; title: string; entries: T[]; machine?: string; render: (e: T) => ReactNode }) {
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

const whenRuns = (j: RunsJob) => (!j.enabled ? 'switched off' : j.schedules.length ? j.schedules.map(describeCron).join(', ') : 'without a schedule')
const Jobs = ({ jobs }: { jobs: RunsJob[] }) => <>{jobs.map((j, i) => <span key={j.id}>{i > 0 && ', '}<a href={`#/jobs/def/${j.id}`}>{j.name}</a> ({whenRuns(j)})</span>)}</>
const folder = (f: RunsFolder) => <>
  <span className="mono">{f.path}</span>
  <span className="muted small"> {[{ nfs: 'NFS', smb: `SMB as ${f.share}`, folder: 'no share', volume: 'volume' }[f.kind], f.readonly && 'read-only', f.open_to.length > 0 && `for ${f.open_to.join(', ')}`].filter(Boolean).join(', ')}</span>
</>

function Machine({ m, backups, limited }: { m: RunsMachine; backups: BackupOverview | null; limited: boolean }) {
  const applied = m.jobs.filter((j) => j.actions.some((a) => SOFTWARE.includes(a)))
  // a job that also works on other machines is not in the list of a limited account
  const backed = m.jobs.filter((j) => j.actions.includes('vm-backup'))
  const others = m.jobs.map((j) => ({ ...j, actions: j.actions.filter((a) => a !== 'vm-backup' && !SOFTWARE.includes(a)) })).filter((j) => j.actions.length > 0)
  const base = m.modules.filter((x) => x.by.kind === 'baseline')
  const names = (list: RunsMachine['modules']) => list.map((x) => moduleLabel(x.id, x.name)).join(', ')
  const last = backupText(backups?.machines.find((b) => b.name === m.name), backups)
  return (
    <article className="wr-row" aria-label={m.name}>
      <div className="wr-who">
        <span title={KIND[m.kind]}><IconTile look={KIND_LOOK[m.kind]} size={16} /><span className="sr-only">{KIND[m.kind]}</span></span>
        <div>
          <a className="mrow-label" href={machineHref(m.name, m.kind)}>{m.name}</a>
          <div>{m.address ? <span className="ip">{m.address}</span> : <span className="sub-line">no address yet</span>}</div>
          {!m.started && <div className="sub-line">not started in the spec</div>}
          {m.tags.length > 0 && <div className="chips small">{m.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}</div>}
        </div>
      </div>
      <div className="wr-cells">
        {m.apps.length > 0 && (
          <Cell look={LOOK.apps} title="Apps"><ul>{m.apps.map((a) => <li key={a.id}><a href={`#/apps/${a.id}`}>{a.name}</a>{a.part === 'database' && <span className="muted small"> its database</span>}</li>)}</ul></Cell>
        )}
        <Cell look={LOOK.modules} title="Software">
          {m.modules.length === 0 && <p className="muted small">No modules</p>}
          {byOrigin(m.modules.filter((x) => x.by.kind !== 'baseline')).map(({ by, list }) => (
            <div key={`${by.kind} ${by.id}`} className="wr-group">
              <p>{names(list)}</p>
              <p className="sub-line wrap"><By by={by} machine={m.name} /></p>
            </div>
          ))}
          {/* the same on almost every machine: there when somebody asks for it */}
          {base.length > 0 && <details className="wr-group"><summary>{base.length} from the baseline</summary><p>{names(base)}</p><p className="sub-line wrap"><By by={base[0].by} /></p></details>}
          {m.modules.length > 0 && <p className="sub-line wrap">{applied.length > 0 ? <>applied by <Jobs jobs={applied} /></> : limited ? 'by no job you can see' : 'applied by hand, by no job'}</p>}
        </Cell>
        <Entries look={LOOK.dns} title="DNS records" entries={m.dns} render={(d) => <><span className="mono">{d.name}</span>{d.type === 'CNAME' && <span className="muted small"> alias{d.value && ` of ${d.value}`}</span>}</>} />
        <Entries look={LOOK.proxy} title="Proxy hosts" entries={m.proxy} render={(p) => <><span className="mono">{p.domains.join(', ')}</span><span className="muted small"> to port {p.target.split(':').pop()}</span></>} />
        <Entries look={LOOK.nas} title="NAS folders" entries={m.nas} render={folder} />
        {m.kind !== 'host' && (
          <Cell look={LOOK.backup} title="Backup">
            {last.text && <p className={last.tone ? `${last.tone}-text` : undefined}>{last.text}</p>}
            <p className="sub-line wrap">{backed.length > 0 ? <>job <Jobs jobs={backed} /></> : limited ? 'No job you can see backs it up' : 'No job backs it up'}</p>
          </Cell>
        )}
        {others.length > 0 && (
          <Cell look={LOOK.jobs} title="Other jobs">
            <ul>{others.map((j) => <li key={j.id}><a href={`#/jobs/def/${j.id}`}>{j.name}</a><span className="muted small"> {j.actions.join(', ')}, {whenRuns(j)}</span></li>)}</ul>
          </Cell>
        )}
      </div>
    </article>
  )
}

/** Every text of an entry, to search in. */
const words = (v: unknown): string => (v && typeof v === 'object' ? Object.values(v).map(words).join(' ') : String(v ?? ''))

/** What runs where: per machine everything Proxer puts on it or points at it, each with the job behind it. */
export default function WhatRuns() {
  const [data, setData] = useState(() => seen<Report>('/api/what-runs'))
  const [backups, setBackups] = useState(() => seen<BackupOverview>('/api/backups'))
  const [error, setError] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const { limited } = useRole()
  useEffect(() => {
    api.whatRuns().then(setData).catch((e) => setError((e as Error).message))
    api.backups().then(setBackups).catch(() => {})
  }, [])
  const text = q.trim().toLowerCase()
  const texts = useMemo(() => new Map((data?.machines ?? []).map((m) => [m.name, words(m).toLowerCase()])), [data])
  if (!data) return error ? <><header className="page-head"><h1>What runs where</h1></header><ErrorBox error={error} /></> : <PageSkeleton title="What runs where" />
  const hit = (e: unknown) => !text || words(e).toLowerCase().includes(text)
  const machines = data.machines.filter((m) => !text || texts.get(m.name)?.includes(text))
  const { dns, proxy, nas } = data.elsewhere
  const rest = { dns: dns.filter(hit), proxy: proxy.filter(hit), nas: nas.filter(hit) }
  const more = rest.dns.length + rest.proxy.length + rest.nas.length > 0
  return (
    <>
      <header className="page-head">
        <div>
          <h1>What runs where</h1>
          <p>Every machine with what Proxer puts on it or points at it, and where each part is written down. This is what is wanted; whether it is so already is on the page of each part.</p>
        </div>
      </header>
      <ErrorBox error={error} />
      {data.unread.map((u) => <div key={u.id} className="error" role="alert"><Icon name="alert" /><span>The connection <a href={`#/integrations/${u.id}`}>{u.name}</a> is left out, its settings do not load: {u.error}</span></div>)}
      {data.machines.length + dns.length + proxy.length + nas.length > 0 && (
        <div className="toolbar"><input className="search" type="search" aria-label="Search" placeholder="Search machine, app, domain, job" value={q} onChange={(e) => setQ(e.target.value)} />
          {text && <span className="muted small" role="status">{machines.length} of {data.machines.length} {data.machines.length === 1 ? 'machine' : 'machines'}</span>}</div>
      )}
      {data.machines.length === 0 && <p className="muted">{limited ? 'No machine group gives you access to a machine yet.' : <>There is no machine yet. <a href="#/vms/new">Create the first one</a></>}</p>}
      {text && machines.length === 0 && !more && <p className="muted">Nothing here contains “{q.trim()}”.</p>}
      {machines.length > 0 && <section className="mlist" aria-label="Machines">{machines.map((m) => <Machine key={m.name} m={m} backups={backups} limited={limited} />)}</section>}
      {more && (
        <section className="mlist" aria-label="Not about a machine">
          <div className="mlist-head"><h2>Not about a machine</h2><span>Leads to something Proxer has no machine for, or is open to more than its machines</span></div>
          <div className="wr-cells wide">
            <Entries look={LOOK.dns} title="DNS records" entries={rest.dns} render={(d) => <><span className="mono">{d.name}</span><span className="muted small"> {d.type === 'CNAME' ? 'alias of ' : ''}{d.value}</span></>} />
            <Entries look={LOOK.proxy} title="Proxy hosts" entries={rest.proxy} render={(p) => <><span className="mono">{p.domains.join(', ')}</span><span className="muted small"> to {p.target}</span></>} />
            <Entries look={LOOK.nas} title="NAS folders" entries={rest.nas} render={folder} />
          </div>
        </section>
      )}
    </>
  )
}
