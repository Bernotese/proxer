import { useCallback, useEffect, useState } from 'react'
import { seen } from '../answers'
import { api } from '../api'
import DocsLink from '../components/DocsLink'
import GoodToKnow, { NoBackupPlace } from '../components/GoodToKnow'
import { appBackup, appLook, appState, chain, waitingVersion } from '../apps'
import { AppIcon, AppNow, AppTable, Chain } from '../components/AppParts'
import { Icon } from '../components/icons'
import { useLiveStatus } from '../components/LiveStatus'
import { IconTile, runLook } from '../components/looks'
import RowMenu, { type MenuEntry } from '../components/RowMenu'
import ServiceChecks from '../components/ServiceChecks'
import { Badge, Card, Empty, ErrorBox, ErrorText, Led, Modal } from '../components/ui'
import { useRole } from '../me'
import { blocker, useNeeds } from '../needs'
import { appStateOf, useStates } from '../states'
import { go, setFlash, takeFlash } from '../router'
import type { AppOut, AppPreview, AppSetOut, AppsReport, BackupOverview, Job, RestoreTestList, ServiceReport } from '../types'
import { ago, runTitle, tone as runTone } from './jobUtils'
import { LastTest } from './RestoreTests'

const POLL_MS = 10000
const RUNS = 6
const DATABASE = { bundled: 'in a container of the app', existing: 'on a server that was there', new: 'on a server Proxer set up' }
/** Something the page can do without: what is refused or fails is left out, the page itself stays. */
const quiet = <T,>(p: Promise<T>, set: (v: T) => void) => {
  let gone = false
  p.then((v) => { if (!gone) set(v) }).catch(() => {})
  return () => { gone = true }  // a later question took its place
}

/** Every app Proxer looks after. */
export default function Apps() {
  const { writes, limited } = useRole()
  const [offered, setOffered] = useState<Record<string, string>>({})  // the hub's newer versions, by what the app is
  const [apps, setApps] = useState(() => seen<AppsReport>('/api/apps')?.apps ?? null)
  const [broken, setBroken] = useState(() => seen<{ broken: Record<string, string> }>('/api/apps')?.broken ?? {})
  const [sets, setSets] = useState(() => seen<{ sets: AppSetOut[] }>('/api/app-sets')?.sets ?? [])
  const [services, setServices] = useState(() => seen<ServiceReport>('/api/service-checks?history=true')?.machines ?? [])
  const [backups, setBackups] = useState(() => seen<BackupOverview>('/api/backups'))
  const [tests, setTests] = useState(() => seen<RestoreTestList>('/api/restore-tests')?.tests ?? [])
  const [error, setError] = useState<string | null>(null)
  const [flash] = useState(takeFlash)
  useEffect(() => {
    let gone = false
    const load = () => {
      if (document.hidden) return
      api.apps().then((r) => { if (!gone) { setApps(r.apps); setBroken(r.broken); setError(null) } }).catch((e) => { if (!gone) setError((e as Error).message) })
      quiet(api.serviceChecks(true), (r) => setServices(r.machines))
    }
    load()
    quiet(api.appSets(), (r) => setSets(r.sets)); quiet(api.backups(), setBackups); quiet(api.restoreTests(), (r) => setTests(r.tests))
    if (!limited) quiet(api.hub(), (h) => setOffered(Object.fromEntries((h.app_sets ?? []).filter((s) => s.update).map((s) => [s.id, s.update!]))))
    const t = window.setInterval(load, POLL_MS)
    return () => { gone = true; window.clearInterval(t) }
  }, [limited])
  const states = useStates()
  const looks = (apps ?? []).map((a) => appLook(a, appStateOf(states, a.app.id)))
  const count = (tone: string) => looks.filter((s) => s.tone === tone).length
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Apps</h1>
          {apps && apps.length > 0 && <div className="page-facts" role="status">
            <span className="fact"><strong>{apps.length}</strong> {apps.length === 1 ? 'app' : 'apps'}</span>
            {count('ok') > 0 && <span className="fact"><Led tone="ok" /><strong>{count('ok')}</strong> {count('ok') === 1 ? 'is' : 'are'} fine</span>}
            {count('bad') > 0 && <span className="fact"><Led tone="bad" /><strong>{count('bad')}</strong> with a problem</span>}
          </div>}
          <p>Finished applications on your machines. <DocsLink to="apps" /></p>
        </div>
        {writes && apps && apps.length > 0 && <button className="primary" onClick={() => go('/apps/new')}><Icon name="plus" />Add app</button>}
      </header>
      {flash && <p className="ok-text" role="status">{flash}</p>}
      <ErrorBox error={error} />
      <GoodToKnow ids={['app_updates', 'app_address']} warn />
      {Object.entries(broken).map(([id, why]) => <p key={id} className="bad-text small" role="alert"><Led tone="bad" /> <a href={`#/code/apps/${id}.yaml`}>apps/{id}.yaml</a> cannot be read: {why}</p>)}
      {apps?.length === 0 && <Card><Empty title="No apps yet"
        action={writes ? <button className="primary" onClick={() => go('/apps/new')}><Icon name="plus" />Add the first app</button> : undefined}>
        Pick one, such as Paperless-ngx or Immich, and say where it runs. Proxer sets up the rest.</Empty></Card>}
      {apps && apps.length > 0 && <Card><AppTable apps={apps} offered={offered} sets={sets} services={services} backups={backups} tests={tests} /></Card>}
    </>
  )
}

/** One app: how it is, how it is connected, and what can be done with it. */
export function AppPage({ id }: { id: string }) {
  const { canOn, canWrite, limited } = useRole()
  const [offered, setOffered] = useState<string | null>(null)  // a newer version that is only in the hub
  const live = useLiveStatus()
  const own = appStateOf(useStates(), id)
  const [a, setA] = useState(() => seen<AppsReport>('/api/apps')?.apps.find((x) => x.app.id === id) ?? null)
  const [error, setError] = useState<string | null>(null)
  const [set, setSet] = useState<AppSetOut>()
  const [nodes, setNodes] = useState<Record<string, boolean>>({})
  const [hosts, setHosts] = useState<string[]>([])
  const [backups, setBackups] = useState(() => seen<BackupOverview>('/api/backups'))
  const [tests, setTests] = useState(() => seen<RestoreTestList>('/api/restore-tests')?.tests ?? [])
  const [jobs, setJobs] = useState(() => seen<Job[]>('/api/jobs') ?? [])
  const [look, setLook] = useState<AppPreview['address'] | null>(null)
  const [dialog, setDialog] = useState<'update' | 'remove' | 'forget' | null>(null)
  const [flash] = useState(takeFlash)
  const load = useCallback(() => {
    quiet(api.jobs(), setJobs)
    return api.app(id).then((r) => { setA(r); setError(null) }).catch((e) => setError((e as Error).message))
  }, [id])
  useEffect(() => {
    void load()
    quiet(api.backups(), setBackups); quiet(api.restoreTests(), (r) => setTests(r.tests)); quiet(api.hosts(), (r) => setHosts(r.hosts.map((h) => h.host.name)))
    quiet(api.nodes(), (r) => setNodes(Object.fromEntries((r.nodes ?? []).map((n) => [String(n.node), n.status === 'online']))))
    const t = window.setInterval(() => { if (!document.hidden) void load() }, POLL_MS)
    return () => window.clearInterval(t)
  }, [load])
  const spec = a?.app, setId = spec?.set, version = spec?.version
  useEffect(() => { if (setId) return quiet(api.appSet(setId, version), setSet) }, [setId, version])
  useEffect(() => { if (setId && !limited) return quiet(api.hub(), (h) => setOffered(h.app_sets?.find((s) => s.id === setId)?.update ?? null)) }, [setId, limited])
  // whether the record and the proxy host are there: asks both connections, so once per address and not with every poll
  const asks = !limited && spec?.address.name && (spec.address.dns || spec.address.proxy) ? JSON.stringify(spec) : ''
  useEffect(() => { if (asks) return quiet(api.previewApp(JSON.parse(asks)), (p) => setLook(p.address)) }, [asks])

  const start = async (action: 'app-install' | 'app-remove', options: Record<string, unknown> = {}) => {
    setError(null)
    try { const job = await api.startJob(action, id, options); go(`/jobs/${job.id}`) } catch (e) { setError((e as Error).message); setDialog(null) }
  }
  const getAndUpdate = async (v: string) => {
    setError(null)
    try { await api.hubInstallAppSet(setId!, v); go(`/apps/${id}/edit/${v}`) } catch (e) { setError((e as Error).message) }
  }
  const back = <a className="muted small" href="#/apps">← Apps</a>
  if (!a || !spec) return <>{back}{error ? <ErrorBox error={error} /> : <p className="muted" role="status">Loading the app…</p>}</>

  const state = appState(a), waiting = waitingVersion(a), busy = state.tone === 'busy', db = spec.needs.database
  const machines = [...new Set([spec.machine, ...(db?.machine ? [db.machine] : [])])]
  const may = canOn(machines)
  const runs = jobs.filter((j) => (j.action.startsWith('app-') && j.target === id) || j.target === spec.machine || j.machines?.includes(spec.machine)).slice(0, RUNS)
  const backup = appBackup(backups?.machines.find((m) => m.name === spec.machine), backups)
  const menu: MenuEntry[] = [
    ...(a.running ? [{ label: 'Set up again', icon: 'play', note: 'Checks every part and repairs what differs', disabled: busy, onPick: () => void start('app-install') }] : []),
    { label: 'Show the file', icon: 'code', href: `#/code/apps/${id}.yaml` },
    ...(a.running || a.last_run ? [{ label: 'Remove…', icon: 'trash', note: 'Takes the app off its machine, its data stays', disabled: busy, onPick: () => setDialog('remove') }] : []),
    { label: 'Forget…', icon: 'x', note: 'Proxer no longer looks after it, it keeps running', disabled: busy, onPick: () => setDialog('forget') },
  ]
  return (
    <>
      <header className="page-head">
        <div className="app-title">
          <AppIcon set={set} size={22} />
          <div>
            {back}
            <h1>{a.name}</h1>
            <div className="page-facts" role="status"><AppNow s={appLook(a, own)} own={own} reason /></div>
          </div>
        </div>
        <div className="row gap wrap">
          {a.url && <a className="btn-link" href={a.url} target="_blank" rel="noreferrer"><Icon name="globe" />Open</a>}
          {may && <button disabled={busy} onClick={() => go(`/apps/${id}/edit`)}><Icon name="edit" />Change</button>}
          {may && !a.running && <button className="primary" disabled={busy || !!a.problem} onClick={() => start('app-install')}><Icon name="play" />{own?.state === 'incomplete' ? 'Continue' : 'Install'}</button>}
          {may && a.running && !waiting && own?.next && ['continue', 'rollout'].includes(own.next) && <button className="primary" title="Checks every part and does what is missing" disabled={busy} onClick={() => start('app-install')}><Icon name="play" />{own.next === 'continue' ? 'Continue' : 'Roll out'}</button>}
          {may && waiting && <button className="primary" disabled={busy} onClick={() => setDialog('update')}><Icon name="updates" />Install {waiting}</button>}
          {may && a.running && !waiting && a.update && <button className="primary" disabled={busy} onClick={() => go(`/apps/${id}/edit/${a.update}`)}><Icon name="updates" />Update to {a.update}</button>}
          {may && canWrite && a.running && !waiting && !a.update && offered && <button className="primary" disabled={busy} onClick={() => void getAndUpdate(offered)}><Icon name="updates" />Update to {offered}</button>}
          {may && <RowMenu of={a.name} entries={menu} />}
        </div>
      </header>
      {flash && <p className="warn-text" role="status"><ErrorText error={flash} /></p>}
      <ErrorBox error={error} />
      {a.problem && <p className="bad-text" role="alert">{a.problem}</p>}
      <div className="stack">
        {a.switched_off?.length ? <div className="row gap wrap center"><span className="warn-text"><Led tone="warn" /> Switched off, but still on {spec.machine}: {a.switched_off.join(', ')}</span>
          {may && a.running && !waiting && <button disabled={busy} onClick={() => void start('app-install')}>Set up again</button>}</div> : null}
        <Chain nodes={chain(a, { live, nodes, backups, look, hosts })} />
        {a.running && [...new Set(a.checks.map((c) => c.machine))].map((m, _, all) => <ServiceChecks key={m} name={m} only={a.modules} title={all.length > 1 ? `Does it answer? On ${m}` : 'Does it answer?'} />)}
        <div className="over-two">
          <Card title="Lately on this app and its machine" actions={<a className="dash-more" href="#/runs">All runs<Icon name="right" size={14} /></a>}>
            {runs.length === 0 ? <p className="muted small">Nothing ran yet.</p> : <ul className="dash-list">{runs.map((j) => (
              <li key={j.id}><a className="dash-row over-line" href={`#/jobs/${j.id}`}><Led tone={runTone(j.status)} label={j.status} /><IconTile look={runLook(j.action)} size={12} />
                <span className="dash-row-main">{runTitle(j)}</span><span className="over-when">{ago(j.finished ?? j.created)}</span></a></li>
            ))}</ul>}
          </Card>
          <Card title="What it is made of">
            <dl className="app-facts">
              <dt>App</dt><dd>{set?.name ?? spec.set} {a.running ?? spec.version}{set?.homepage && <> · <a href={set.homepage} target="_blank" rel="noreferrer">website</a></>}</dd>
              {!!a.own_images?.length && <><dt>Own versions</dt><dd title="Newer than those the app came with, taken over on the Updates page">{a.own_images.map((image) => <div key={image}><code>{image}</code></div>)}</dd></>}
              <dt>Machine</dt><dd><a href={hosts.includes(spec.machine) ? `#/hosts/${spec.machine}` : `#/vms/${spec.machine}`}>{spec.machine}</a></dd>
              {db && <><dt>Database</dt><dd>{db.machine ? `${db.engine ?? 'server'} on ${db.machine}, ` : ''}{DATABASE[db.use]}</dd></>}
              {spec.address.certificate && <><dt>Certificate</dt><dd className="break">{spec.address.certificate}</dd></>}
              <dt>Modules</dt><dd className="chips">{a.modules.map((m) => <a key={m} className="chip" href={`#/modules/${m.split('@')[0]}`}>{m}</a>)}{a.shared.map((m) => <a key={m} className="chip tag" title="Belongs to the machine, other apps can use it too" href={`#/modules/${m}`}>{m}</a>)}</dd>
              {a.secrets_set.length > 0 && <><dt>Passwords</dt><dd>{a.secrets_set.length} in the <a href="#/secrets">secret store</a></dd></>}
              <dt>Backup</dt><dd>{backup.text ? <a className={backup.tone ? `${backup.tone}-text` : undefined} href="#/backups">{backup.text}</a> : <span className="muted">not known</span>}</dd>
              {!hosts.includes(spec.machine) && <><dt>Restore test</dt><dd><LastTest test={tests.find((t) => t.machine === spec.machine)} /></dd></>}
            </dl>
          </Card>
        </div>
      </div>
      {dialog === 'update' && <UpdateDialog a={a} version={waiting!} machines={machines} host={machines.find((m) => hosts.includes(m))} onClose={() => setDialog(null)} onStart={(backupFirst) => start('app-install', backupFirst ? {} : { backup: false })} />}
      {dialog === 'remove' && (
        <Confirm title={`Remove ${a.name}?`} action="Remove the app" onClose={() => setDialog(null)} onConfirm={() => start('app-remove')}>
          <p>This stops the app on {spec.machine} and removes what Proxer set up{spec.address.name ? `, with the DNS record and the proxy host of ${spec.address.name}` : ''}.</p>
          <p><strong>Its data stays</strong>: folders, volumes, the database and the generated passwords. <DocsLink to="appRemove" /></p>
        </Confirm>
      )}
      {dialog === 'forget' && (
        <Confirm title={`Forget ${a.name}?`} action="Forget the app" onClose={() => setDialog(null)} onConfirm={async () => {
          try { const r = await api.forgetApp(id); setFlash(`${a.name} is no longer in Proxer. ${r.note}`); go('/apps') } catch (e) { setError((e as Error).message); setDialog(null) }
        }}>
          <p>The app keeps running on {spec.machine}, but Proxer no longer checks or updates it. <DocsLink to="appRemove" /></p>
          {(spec.address.dns || spec.address.proxy) && <p>The next DNS and proxy apply removes the entries of {spec.address.name}.</p>}
        </Confirm>
      )}
    </>
  )
}

function Confirm({ title, action, children, onClose, onConfirm }: { title: string; action: string; children: React.ReactNode; onClose: () => void; onConfirm: () => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  return (
    <Modal title={title} onClose={onClose}>
      {children}
      <div className="row gap modal-foot"><span className="grow" /><button onClick={onClose}>Cancel</button>
        <button className="danger" disabled={busy} onClick={() => { setBusy(true); void onConfirm() }}>{action}</button></div>
    </Modal>
  )
}

/** `host`: a physical machine of the app, which Proxmox cannot back up. */
function UpdateDialog({ a, version, machines, host, onClose, onStart }: { a: AppOut; version: string; machines: string[]; host?: string; onClose: () => void; onStart: (backupFirst: boolean) => Promise<void> }) {
  const [wanted, setBackup] = useState(true)
  const backup = wanted && !host
  const { features } = useNeeds()
  const gap = backup && !a.backed_up ? blocker(features?.find((f) => f.id === 'app_updates')) : undefined
  const others = machines.filter((m) => m !== host).join(' and ')
  const [busy, setBusy] = useState(false)
  return (
    <Modal title={`Update ${a.name} from ${a.running} to ${version}`} onClose={onClose}>
      <label className="check"><input type="checkbox" checked={backup} disabled={!!host} onChange={(e) => setBackup(e.target.checked)} /> Back up {machines.join(' and ')} first</label>
      <p className="muted small">{host ? `Proxmox cannot back up the physical host ${host}. Back it up yourself first.${others && ` ${others} gets no backup either: start one under Backups first.`}`
        : backup && a.backed_up ? 'Uses the backup of an earlier try, less than a day old.'
        : backup ? 'If the backup fails, nothing is updated. Data on a NAS is not in it.' : 'Without a backup there is no way back once the new version changes the data.'}</p>
      {gap && <NoBackupPlace need={gap} />}
      <div className="row gap modal-foot"><Badge>{a.running} → {version}</Badge><span className="grow" /><button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy || !!gap} onClick={() => { setBusy(true); void onStart(backup) }}>Update</button></div>
    </Modal>
  )
}
