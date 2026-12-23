import { useEffect, useId, useState } from 'react'
import { api } from '../api'
import { DnsMachinesFields, DnsRecordFields } from '../components/DnsFields'
import { CommandFields, HttpFields, WaitFields } from '../components/FreeStepFields'
import { HostPicker } from '../components/HostPicker'
import { InputField } from '../components/ModuleInputs'
import { FolderFields } from '../components/NasFolder'
import { ProxyHostFields } from '../components/ProxyHostFields'
import { Badge, Card, ErrorBox, Field, FormArea, ReadOnlyNote } from '../components/ui'
import { WebhookPicker } from '../components/WebhookPicker'
import { AddCopy, inputOf, isStored, moduleKey, moduleLabel, pickable } from '../modules'
import { go, useDirtyGuard } from '../router'
import { useRole } from '../me'
import type { CommandOpts, DnsMachinesOpts, DnsRecordOpts, HttpOpts, ImageOut, IntegrationOut, JobDef, JobDefAction, MachineRef, Module, NasFolder, NotifyOn, PbsKeep, PipelineStep, ProxyHostOpts, Stage, WaitOpts } from '../types'
import { KeepFields } from './Backups'
import { PipelineGraph } from './JobParts'
import { KEEP_DEFAULT, copy, curlFor, describeCron, graphFromDef, when } from './jobUtils'

const ACTIONS: { id: JobDefAction; label: string; help: string }[] = [
  { id: 'configure', label: 'Configure', help: 'Run modules on the guests (check, then fix)' },
  { id: 'check', label: 'Check', help: 'Modules in check mode: report drift, change nothing' },
  { id: 'deploy', label: 'Deploy', help: 'Apply on Proxmox, then configure the guests' },
  { id: 'apply', label: 'Apply', help: 'Create and change the VMs on Proxmox' },
  { id: 'plan', label: 'Plan', help: 'What an apply would change (read-only)' },
  { id: 'drift', label: 'Drift check', help: 'Compare Proxmox and the guests with the spec' },
  { id: 'service-check', label: 'Service check', help: 'Do the services answer? Asks the service checks of the modules (read-only)' },
  { id: 'space-check', label: 'Space check', help: 'How full are the disks of the machines and the storages of Proxmox? Fails when one is over the limit (read-only)' },
  { id: 'updates', label: 'Update check', help: 'Pending apt packages and container images' },
  { id: 'upgrade', label: 'Upgrade', help: 'Install updates (apt, compose stacks), reboot if wanted' },
  { id: 'power', label: 'Power', help: 'Start, stop, shut down or reboot the machines' },
  { id: 'image-build', label: 'Image build', help: 'Build a new template version of an image' },
  { id: 'dns-record', label: 'DNS record', help: 'One name on a DNS server that points to a machine, an address or another name' },
  { id: 'dns-machines', label: 'DNS records of machines', help: 'A name on a DNS server for every machine you pick, pointing at its address' },
  { id: 'dns-check', label: 'DNS check', help: 'DNS connections: which records are missing, different or in conflict (read-only)' },
  { id: 'dns-apply', label: 'DNS apply', help: 'DNS connections: create and update the records, remove Proxer’s own that are no longer wanted' },
  { id: 'proxy-host', label: 'Proxy host', help: 'A name on the reverse proxy that leads to a machine or an address, with its certificate' },
  { id: 'proxy-check', label: 'Proxy check', help: 'Proxy connections (Nginx Proxy Manager): which proxy hosts are missing, different or in conflict, which certificates are to renew (read-only)' },
  { id: 'proxy-apply', label: 'Proxy apply', help: 'Proxy connections: create and update the proxy hosts, upload renewed certificates from the secret store, remove Proxer’s own hosts that are no longer wanted' },
  { id: 'nas-share', label: 'NAS share', help: 'One folder on the NAS: creates its dataset and shares it over NFS or SMB. Data is never deleted' },
  { id: 'nas-check', label: 'NAS check', help: 'NAS connections (TrueNAS): which datasets, volumes and shares are missing, different or in conflict (read-only)' },
  { id: 'nas-apply', label: 'NAS apply', help: 'NAS connections: create and update datasets, volumes and shares, remove Proxer’s own shares that are no longer wanted. Data is never deleted' },
  { id: 'vm-backup', label: 'Machine backup', help: 'Back up the machines with Proxmox, one after the other (Backups page). The backup server itself is left out' },
  { id: 'restore-test', label: 'Restore test', help: 'Restore the newest backup of the machines as isolated copies, check them and delete them (Backups page)' },
  { id: 'pbs-check', label: 'Backup server check', help: 'Backup connections (Proxmox Backup Server): do retention and verification match the connection (read-only)' },
  { id: 'pbs-apply', label: 'Backup server apply', help: 'Backup server: set how many backups stay, garbage collection and verification. No backup is removed by this step itself' },
  { id: 'certificate', label: 'Certificate', help: 'Issue or renew a Let’s Encrypt certificate (Certificates page)' },
  { id: 'command', label: 'Own commands', help: 'Run your own commands on the machines, for what no other action does' },
  { id: 'http', label: 'Call a URL', help: 'Send one request, for example to a webhook, and check the answer' },
  { id: 'wait', label: 'Wait for a service', help: 'Go on when a port accepts connections or a URL answers' },
  { id: 'backup', label: 'Proxer’s own backup', help: 'Back up the workspace and Proxer’s own configuration, not the machines' },
]
const EXTRA = { dns: ['record', 'machines'], proxy: ['host'], nas: ['share'], pbs: [] as string[] }
/** Steps that say what is wanted: they are about one connection, which has to be picked. */
const DECLARES: JobDefAction[] = ['dns-record', 'dns-machines', 'proxy-host', 'nas-share']
/** Actions on connections: the capability a connection needs for them, and its word in the UI. */
const CONNECTION: Partial<Record<JobDefAction, { capability: string; word: string }>> = Object.fromEntries(
  ([['dns', 'dns', 'DNS'], ['proxy', 'proxy', 'proxy'], ['nas', 'nas', 'NAS'], ['pbs', 'backup', 'backup']] as const).flatMap(([prefix, capability, word]) => ['check', 'apply', ...EXTRA[prefix]].map((a) => [`${prefix}-${a}`, { capability, word }])),
)
const SCOPED: JobDefAction[] = ['configure', 'check', 'deploy', 'apply', 'updates', 'upgrade', 'power', 'service-check', 'space-check', 'vm-backup', 'restore-test', 'command']
const MODULES: JobDefAction[] = ['configure', 'check', 'deploy']

const newStep = (n = 1): PipelineStep => ({
  name: `step ${n}`, action: 'configure', hosts: { all: true, names: [], tags: [], exclude: [] }, modules: null, target: null, options: {}, continue_on_error: false,
})
const emptyJob = (): JobDef => ({
  id: '', name: '', description: '', enabled: true, stages: [{ name: 'configure', steps: [newStep()] }],
  triggers: { schedules: [], api: false }, notify: { discord: null, channels: [] }, params: {},
})

function move<T>(list: T[], i: number, d: number): T[] {
  const j = i + d
  if (j < 0 || j >= list.length) return list
  const out = [...list]
  ;[out[i], out[j]] = [out[j], out[i]]
  return out
}

export default function JobEditor({ id }: { id?: string }) {
  const [jd, setJd] = useState<JobDef | null>(id ? null : emptyJob())
  const [secretsSet, setSecretsSet] = useState<string[]>([])
  const [token, setToken] = useState<{ created: number; last_used: number | null } | null>(null)
  const [vms, setVms] = useState<MachineRef[]>([])
  const [mods, setMods] = useState<Module[]>([])
  const [images, setImages] = useState<ImageOut[]>([])
  const [connections, setConnections] = useState<IntegrationOut[]>([])
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  // the job as loaded (or the empty one): anything else is an unsaved change
  const [clean, setClean] = useState(() => JSON.stringify(jd))
  const { canWrite, role } = useRole()
  const dirty = !!jd && JSON.stringify(jd) !== clean
  const leave = useDirtyGuard(dirty && canWrite)

  useEffect(() => {
    if (id) api.jobDef(id).then((o) => { setJd(o.job); setClean(JSON.stringify(o.job)); setSecretsSet(o.secrets_set); setToken(o.token) }).catch((e) => setError(e.message))
    api.machines().then(setVms).catch(() => {})
    api.modules().then(setMods).catch(() => {})
    api.images().then((r) => setImages(r.images)).catch(() => {})
    api.integrations().then((r) => setConnections(r.integrations)).catch(() => {})
  }, [id])

  if (!jd) return <ErrorBox error={error} />
  const set = (patch: Partial<JobDef>) => setJd({ ...jd, ...patch })
  const setStage = (i: number, s: Stage) => set({ stages: jd.stages.map((x, j) => (j === i ? s : x)) })

  const save = async () => {
    setSaving(true); setError(null)
    try {
      const o = await api.saveJobDef({ ...jd, name: jd.name || jd.id })
      leave(); go(`/jobs/def/${o.job.id}`)
    } catch (e) { setError((e as Error).message) } finally { setSaving(false) }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <div className="muted small"><a href="#/jobs">Jobs</a> / {id ? <><a href={`#/jobs/def/${id}`}>{id}</a> / edit</> : 'new'}</div>
          <h1>{id ? `Edit ${jd.name || id}` : 'New job'}</h1>
          <p className="muted">Saved as <code>jobs/{jd.id || '<id>'}.yaml</code> and committed. Stages run in order; the steps of a stage one after the other.</p>
        </div>
        <div className="row gap">
          <button onClick={() => go(id ? `/jobs/def/${id}` : '/jobs')}>{canWrite ? 'Cancel' : 'Back'}</button>
          {canWrite
            ? <button className="primary" disabled={saving || !jd.id} onClick={save}>{saving ? 'Saving…' : dirty ? 'Save & commit •' : 'Save & commit'}</button>
            : <ReadOnlyNote role={role} />}
        </div>
      </header>
      <ErrorBox error={error} />
      <FormArea readOnly={!canWrite}>
      <div className="stack">
        <Card title="Job">
          <div className="row gap">
            <Field label="ID" hint={id ? 'The file name; cannot change' : 'lowercase letters, digits, dots and dashes'}>
              <input value={jd.id} disabled={!!id} placeholder="nightly-config" onChange={(e) => set({ id: e.target.value.toLowerCase() })} />
            </Field>
            <Field label="Name"><input value={jd.name} placeholder={jd.id} onChange={(e) => set({ name: e.target.value })} /></Field>
          </div>
          <Field label="Description"><input value={jd.description} onChange={(e) => set({ description: e.target.value })} /></Field>
          <label className="check"><input type="checkbox" checked={jd.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled (schedules and the API trigger only start enabled jobs)</label>
        </Card>

        <Card title="Pipeline preview">
          <PipelineGraph stages={graphFromDef(jd)} />
        </Card>

        {jd.stages.map((stage, si) => (
          <Card key={si} title={`Stage ${si + 1}`} actions={
            <div className="row gap">
              <button className="small" disabled={si === 0} onClick={() => set({ stages: move(jd.stages, si, -1) })}>←</button>
              <button className="small" disabled={si === jd.stages.length - 1} onClick={() => set({ stages: move(jd.stages, si, 1) })}>→</button>
              <button className="small" disabled={jd.stages.length === 1} onClick={() => set({ stages: jd.stages.filter((_, j) => j !== si) })}>Remove stage</button>
            </div>
          }>
            <Field label="Stage name"><input value={stage.name} onChange={(e) => setStage(si, { ...stage, name: e.target.value })} /></Field>
            <div className="stack tight">
              {stage.steps.map((step, sj) => (
                <StepEditor key={sj} params={Object.keys(jd.params)} step={step} index={sj} count={stage.steps.length} vms={vms} mods={mods} images={images} connections={connections}
                  secretsSet={secretsSet}
                  onChange={(s) => setStage(si, { ...stage, steps: stage.steps.map((x, j) => (j === sj ? s : x)) })}
                  onMove={(d) => setStage(si, { ...stage, steps: move(stage.steps, sj, d) })}
                  onRemove={() => setStage(si, { ...stage, steps: stage.steps.filter((_, j) => j !== sj) })} />
              ))}
            </div>
            <button style={{ marginTop: 10 }} onClick={() => setStage(si, { ...stage, steps: [...stage.steps, newStep(stage.steps.length + 1)] })}>+ Add step</button>
          </Card>
        ))}
        <div><button onClick={() => set({ stages: [...jd.stages, { name: `stage ${jd.stages.length + 1}`, steps: [newStep()] }] })}>+ Add stage</button></div>

        <div className="split">
          <SchedulesCard jd={jd} set={set} />
          <ApiCard jd={jd} set={set} saved={!!id} token={token} setToken={setToken} />
        </div>
        <div className="split">
          <NotifyCard jd={jd} set={set} />
          <ParamsCard jd={jd} set={set} />
        </div>
      </div>
      </FormArea>
    </>
  )
}

// --- one step ----------------------------------------------------------------------------------------
function StepEditor({ params, step, index, count, vms, mods, images, connections, secretsSet, onChange, onMove, onRemove }: {
  params: string[]
  step: PipelineStep; index: number; count: number; vms: MachineRef[]; mods: Module[]; images: ImageOut[]; connections: IntegrationOut[]; secretsSet: string[]
  onChange: (s: PipelineStep) => void; onMove: (d: number) => void; onRemove: () => void
}) {
  const set = (patch: Partial<PipelineStep>) => onChange({ ...step, ...patch })
  const opt = (k: string, v: unknown) => set({ options: { ...step.options, [k]: v } })
  const o = step.options
  const lockedId = useId()
  const help = ACTIONS.find((a) => a.id === step.action)?.help
  const connection = CONNECTION[step.action]
  const fitting = (a: JobDefAction) => connections.filter((i) => CONNECTION[a] && i.capabilities.includes(CONNECTION[a].capability))
  const declares = DECLARES.includes(step.action)
  const isShare = step.action === 'nas-share'
  const targetFor = (a: JobDefAction) => {
    const same = !!CONNECTION[a] && CONNECTION[a].capability === CONNECTION[step.action]?.capability
    return (same && step.target) || (DECLARES.includes(a) ? fitting(a)[0]?.id ?? null : null)
  }
  // the datasets the NAS has, to pick a folder from
  const [paths, setPaths] = useState<string[]>([])
  useEffect(() => {
    if (!isShare || !step.target) return
    let gone = false
    api.nas(step.target).then((d) => { if (!gone) setPaths((d.report?.items ?? []).filter((i) => i.kind === 'dataset' && i.type === 'filesystem' && i.path && i.status !== 'create').map((i) => i.path!)) }).catch(() => {})
    return () => { gone = true }
  }, [isShare, step.target])
  return (
    <div className="step-edit">
      <div className="row gap center between">
        <strong>Step {index + 1}</strong>
        <div className="row gap">
          <button className="small" disabled={index === 0} onClick={() => onMove(-1)}>↑</button>
          <button className="small" disabled={index === count - 1} onClick={() => onMove(1)}>↓</button>
          <button className="small" onClick={onRemove} disabled={count === 1}>Remove</button>
        </div>
      </div>
      <div className="row gap">
        <Field label="Name"><input value={step.name} onChange={(e) => set({ name: e.target.value })} /></Field>
        <Field label="Action" hint={help}>
          <select value={step.action} onChange={(e) => {
            const a = e.target.value as JobDefAction
            set({ action: a, modules: MODULES.includes(a) ? step.modules : null, options: {}, target: targetFor(a) })
          }}>
            {ACTIONS.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
          </select>
        </Field>
      </div>
      {SCOPED.includes(step.action) && <HostPicker scope={step.hosts} vms={vms} onChange={(hosts) => set({ hosts })} />}
      {step.action === 'dns-machines' && <HostPicker about scope={step.hosts} vms={vms} onChange={(hosts) => set({ hosts })} />}
      {['apply', 'deploy', 'power', 'vm-backup', 'restore-test'].includes(step.action) && vms.some((v) => v.kind === 'host') && (
        <p className="muted small">{step.action === 'deploy' ? 'On physical hosts this only runs the modules.' : 'Physical hosts have no VM on Proxmox: this step leaves them out.'}</p>
      )}
      {step.action === 'image-build' && (
        <Field label="Image">
          <select value={step.target ?? ''} onChange={(e) => set({ target: e.target.value || null })}>
            <option value="">every image</option>
            {images.map((i) => <option key={i.id} value={i.id}>{i.name} ({i.id})</option>)}
          </select>
        </Field>
      )}
      {connection && (
        <Field label={isShare ? 'NAS' : 'Connection'} hint="Set up under Settings > Connections.">
          <select value={step.target ?? ''} onChange={(e) => set({ target: e.target.value || null, ...(!e.target.value && step.action === 'pbs-apply' && { options: {} }) })}>
            <option value="">{declares ? 'choose…' : `every enabled ${connection.word} connection`}</option>
            {fitting(step.action).map((i) => <option key={i.id} value={i.id}>{i.name || i.id} ({i.label})</option>)}
          </select>
        </Field>
      )}
      {isShare && <FolderFields folder={o as NasFolder} vms={vms} paths={paths} onChange={(f) => set({ options: { ...f } })} />}
      {step.action === 'dns-record' && <DnsRecordFields record={o as DnsRecordOpts} zone={String(connections.find((i) => i.id === step.target)?.config.zone ?? '')} vms={vms} onChange={(r) => set({ options: { ...r } })} />}
      {step.action === 'dns-machines' && <DnsMachinesFields rule={o as DnsMachinesOpts} zone={String(connections.find((i) => i.id === step.target)?.config.zone ?? '')} onChange={(r) => set({ options: { ...r } })} />}
      {step.action === 'proxy-host' && <ProxyHostFields key={step.target} conn={step.target} host={o as ProxyHostOpts} vms={vms} onChange={(h) => set({ options: { ...h } })} />}
      {step.action === 'command' && <CommandFields o={o as CommandOpts} params={params} onChange={(c) => set({ options: { ...c } })} />}
      {step.action === 'http' && <HttpFields o={o as HttpOpts} onChange={(h) => set({ options: { ...h } })} />}
      {step.action === 'wait' && <WaitFields o={o as WaitOpts} vms={vms} onChange={(w) => set({ options: { ...w } })} />}
      {step.action === 'pbs-apply' && (step.target
        ? <>
          <label className="check"><input type="checkbox" checked={!!o.keep} onChange={(e) => { const { keep: _k, ...rest } = o; set({ options: e.target.checked ? { ...rest, keep: KEEP_DEFAULT } : rest }) }} /> <span>Set here how many backups stay. Otherwise the numbers of the connection count.</span></label>
          {!!o.keep && <KeepFields value={{ ...KEEP_DEFAULT, ...(o.keep as Partial<PbsKeep>) }} onChange={(keep) => opt('keep', keep)} />}
        </>
        : <p className="muted small">Pick one connection to set here how many backups stay.</p>)}
      {step.action === 'proxy-apply' && (
        <label className="check"><input type="checkbox" checked={o.delete !== false} onChange={(e) => opt('delete', e.target.checked)} /> remove proxy hosts Proxer owns that are no longer wanted, and superseded certificate uploads</label>
      )}
      {step.action === 'space-check' && (
        <div className="stack tight">
          <Field label="Warn when used (%)" hint="A disk or storage this full fails the step. Channels hear of it once, until there is space again">
            <input type="number" min={1} max={99} value={typeof o.max_used === 'number' ? o.max_used : ''} placeholder="85" onChange={(e) => {
              const { max_used: _m, ...rest } = o
              set({ options: e.target.value ? { ...rest, max_used: Number(e.target.value) } : rest })
            }} />
          </Field>
          <label className="check"><input type="checkbox" checked={o.storages !== false} onChange={(e) => opt('storages', e.target.checked)} /> also check the storages of Proxmox</label>
        </div>
      )}
      {step.action === 'vm-backup' && (
        <div className="row gap">
          <Field label="Storage in Proxmox" hint="Empty = the storage of the backup connection">
            <input className="mono" value={typeof o.storage === 'string' ? o.storage : ''} placeholder="pbs" onChange={(e) => {
              const { storage: _s, ...rest } = o
              set({ options: e.target.value.trim() ? { ...rest, storage: e.target.value.trim() } : rest })
            }} />
          </Field>
          <Field label="Mode" hint="Snapshot keeps the machine running; the others pause or stop it for a consistent copy">
            <select value={typeof o.mode === 'string' ? o.mode : 'snapshot'} onChange={(e) => opt('mode', e.target.value)}>
              <option value="snapshot">Snapshot</option><option value="suspend">Suspend</option><option value="stop">Stop</option>
            </select>
          </Field>
        </div>
      )}
      {step.action === 'restore-test' && (
        <div className="row gap wrap">
          {([['count', 'Machines per run', 'Those that have waited longest for a test. Empty = all of them', 1, 50],
            ['memory_mb', 'Memory of a copy (MB)', 'Empty = as much as the machine has', 128, 1 << 20]] as const).map(([key, label, hint, min, max]) => (
            <Field key={key} label={label} hint={hint}>
              <input type="number" min={min} max={max} value={typeof o[key] === 'number' ? o[key] : ''} onChange={(e) => {
                const rest = { ...o }
                delete rest[key]
                set({ options: e.target.value ? { ...rest, [key]: Number(e.target.value) } : rest })
              }} />
            </Field>
          ))}
        </div>
      )}
      {step.action === 'nas-apply' && (
        <label className="check"><input type="checkbox" checked={o.delete !== false} onChange={(e) => opt('delete', e.target.checked)} /> remove shares Proxer owns that are no longer wanted (their files stay)</label>
      )}
      {step.action === 'dns-apply' && (
        <label className="check"><input type="checkbox" checked={o.delete !== false} onChange={(e) => opt('delete', e.target.checked)} /> remove records Proxer created that are no longer wanted</label>
      )}
      {step.action === 'certificate' && (
        <div className="row gap">
          <Field label="Certificate ID" hint="Empty = every enabled certificate that is due">
            <input className="mono" value={step.target ?? ''} placeholder="every certificate that is due" onChange={(e) => set({ target: e.target.value.trim() || null })} />
          </Field>
          <label className="check"><input type="checkbox" checked={!!o.force} onChange={(e) => opt('force', e.target.checked)} /> renew even when not due</label>
        </div>
      )}
      {step.action === 'upgrade' && (
        <div className="stack tight">
          <div className="row gap wrap">
            {(['apt', 'docker', 'prune', 'reboot'] as const).map((k) => (
              <label key={k} className="check"><input type="checkbox" checked={o[k] === undefined ? k === 'apt' || k === 'docker' : !!o[k]} onChange={(e) => opt(k, e.target.checked)} /> {k === 'reboot' ? 'reboot if required' : k === 'prune' ? 'prune old images' : k}</label>
            ))}
          </div>
          <div className="row gap wrap">
            <Field label="Pilot machine" hint="Staged update: this machine first, the others one by one once it is healthy. The first machine that fails stops the step. Empty = no staging, no health check.">
              <input className="mono" value={typeof o.pilot === 'string' ? o.pilot : ''} placeholder="none" onChange={(e) => {
                const rest = { ...o }
                delete rest.pilot
                delete rest.health_timeout
                const v = e.target.value.trim()
                set({ options: v ? { ...o, pilot: v } : rest })
              }} />
            </Field>
            {!!o.pilot && (
              <Field label="Health check (seconds)" hint="How long a machine may take until its services are up again (10 to 1800)">
                <input type="number" min={10} max={1800} value={typeof o.health_timeout === 'number' ? o.health_timeout : 120} onChange={(e) => opt('health_timeout', Number(e.target.value) || 120)} />
              </Field>
            )}
          </div>
        </div>
      )}
      {(step.action === 'apply' || step.action === 'deploy') && (
        <div className="stack tight">
          <label className="check locked"><input type="checkbox" checked={false} disabled aria-describedby={lockedId} /> allow replacing VMs whose image, storage or node changed</label>
          <label className="check locked"><input type="checkbox" checked={false} disabled aria-describedby={lockedId} /> allow destroying VMs that left the spec</label>
          <p id={lockedId} className="field-hint">Locked in jobs: both delete the VM and its disk, and a job runs unattended. Confirm them on the <a href="#/rollout">Rollout page</a>.</p>
        </div>
      )}
      {step.action === 'drift' && (
        <label className="check"><input type="checkbox" checked={o.guests !== false} onChange={(e) => opt('guests', e.target.checked)} /> also check modules on guests with guest drift on</label>
      )}
      {step.action === 'power' && (
        <Field label="Power action">
          <select value={String(o.action ?? 'start')} onChange={(e) => opt('action', e.target.value)}>
            {['start', 'shutdown', 'stop', 'reboot', 'reset'].map((a) => <option key={a}>{a}</option>)}
          </select>
        </Field>
      )}
      {MODULES.includes(step.action) && <ModulePicker step={step} mods={mods} secretsSet={secretsSet} onChange={(modules) => set({ modules })} />}
      <label className="check small"><input type="checkbox" checked={step.continue_on_error} onChange={(e) => set({ continue_on_error: e.target.checked })} /> continue the pipeline when this step fails</label>
    </div>
  )
}

function ModulePicker({ step, mods, secretsSet, onChange }: { step: PipelineStep; mods: Module[]; secretsSet: string[]; onChange: (m: PipelineStep['modules']) => void }) {
  const list = step.modules
  const byId = Object.fromEntries(mods.map((m) => [m.id, m]))
  return (
    <div className="module-picker">
      <div className="row gap center">
        <span className="field-label">Modules</span>
        <div className="segmented">
          <button className={list === null ? 'active' : ''} onClick={() => onChange(null)}>Each machine's own</button>
          <button className={list !== null ? 'active' : ''} onClick={() => onChange(list ?? [])}>These modules</button>
        </div>
      </div>
      {list === null ? <p className="muted small">Runs the modules each machine has in its spec, baseline first.</p> : (
        <>
          <p className="muted small">Runs exactly these modules, with these inputs, on every matched machine (like a playbook). Secret inputs are stored outside git.</p>
          {list.map((sel, i) => {
            const mod = byId[sel.id]
            const inputs = Object.entries(mod?.inputs ?? {})
            return (
              <div key={moduleKey(sel)} className="app selected">
                <div className="row between center">
                  <span><strong>{moduleLabel(moduleKey(sel), mod?.name)}</strong> <code>{moduleKey(sel)}</code>{!mod && <Badge tone="bad">unknown</Badge>}</span>
                  <span className="row gap">
                    <button className="small" disabled={i === 0} onClick={() => { const n = [...list]; [n[i - 1], n[i]] = [n[i], n[i - 1]]; onChange(n) }}>↑</button>
                    <button className="small" onClick={() => onChange(list.filter((_, j) => j !== i))}>Remove</button>
                  </span>
                </div>
                {inputs.length > 0 && (
                  <div className="app-vars">
                    {inputs.map(([key]) => (
                      <InputField key={key} name={key} module={sel.id} spec={inputOf(mod, sel, key)} value={sel.inputs[key]} isSet={isStored(secretsSet, sel, key)}
                        onChange={(v) => onChange(list.map((x, j) => (j === i ? { ...x, inputs: { ...x.inputs, [key]: v } } : x)))} />
                    ))}
                  </div>
                )}
                {mod?.instances && <AddCopy mod={mod} taken={list.map(moduleKey)} onAdd={(n) => onChange([...list.slice(0, i + 1), n, ...list.slice(i + 1)])} />}
              </div>
            )
          })}
          <select value="" onChange={(e) => e.target.value && onChange([...list, { id: e.target.value, inputs: {} }])}>
            <option value="">+ add module</option>
            {pickable(mods).filter((m) => !list.some((s) => s.id === m.id)).map((m) => <option key={m.id} value={m.id}>{m.name} ({m.id})</option>)}
          </select>
        </>
      )}
    </div>
  )
}

// --- triggers & notifications -------------------------------------------------------------------------
function CronRow({ cron, onChange, onRemove }: { cron: string; onChange: (v: string) => void; onRemove: () => void }) {
  const [info, setInfo] = useState<{ error: string | null; next: number[] } | null>(null)
  useEffect(() => {
    const t = window.setTimeout(() => api.cronPreview(cron).then(setInfo).catch(() => setInfo(null)), 300)
    return () => window.clearTimeout(t)
  }, [cron])
  return (
    <div className="cron-row">
      <div className="row gap center">
        <input className="mono" value={cron} onChange={(e) => onChange(e.target.value)} />
        <button className="small" onClick={onRemove}>Remove</button>
      </div>
      <div className="small">
        {info?.error ? <span className="bad-text">{info.error}</span> : <>
          {describeCron(cron) !== cron && <strong>{describeCron(cron)}</strong>}
          {info && <span className="muted"> · next: {info.next.map((t) => when(t)).join(' · ')}</span>}
        </>}
      </div>
    </div>
  )
}

type CardProps = { jd: JobDef; set: (p: Partial<JobDef>) => void }

function SchedulesCard({ jd, set }: CardProps) {
  const s = jd.triggers.schedules
  const put = (list: string[]) => set({ triggers: { ...jd.triggers, schedules: list } })
  return (
    <Card title="Schedules" actions={<button className="small" onClick={() => put([...s, '0 3 * * *'])}>+ Add</button>}>
      {s.length === 0 && <p className="muted small">No schedule: the job runs when you start it (or via the API).</p>}
      {s.map((c, i) => <CronRow key={i} cron={c} onChange={(v) => put(s.map((x, j) => (j === i ? v : x)))} onRemove={() => put(s.filter((_, j) => j !== i))} />)}
      <p className="muted small">minute hour day month weekday, or @hourly, @daily, @weekly, @monthly. A run that cannot start because another one is busy waits up to 30 minutes.</p>
    </Card>
  )
}

function ApiCard({ jd, set, saved, token, setToken }: CardProps & { saved: boolean; token: { created: number; last_used: number | null } | null; setToken: (t: { created: number; last_used: number | null } | null) => void }) {
  const [shown, setShown] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const rotate = async () => {
    setError(null)
    try { const r = await api.rotateJobToken(jd.id); setShown(r.token); setToken({ created: r.created, last_used: null }) } catch (e) { setError((e as Error).message) }
  }
  const revoke = async () => {
    try { await api.revokeJobToken(jd.id); setToken(null); setShown(null) } catch (e) { setError((e as Error).message) }
  }
  const example = curlFor(jd.id || '<id>', shown ?? '<token>', Object.keys(jd.params).length ? Object.fromEntries(Object.entries(jd.params).map(([k, p]) => [k, p.default ?? ''])) : undefined)
  return (
    <Card title="API trigger">
      <ErrorBox error={error} />
      <label className="check"><input type="checkbox" checked={jd.triggers.api} onChange={(e) => set({ triggers: { ...jd.triggers, api: e.target.checked } })} /> Allow starting this job with its trigger token (no login needed)</label>
      {jd.triggers.api && (
        <div className="stack tight" style={{ marginTop: 10 }}>
          {!saved ? <p className="muted small">Save the job first, then create its token here.</p> : (
            <>
              <div className="row gap center">
                <span className="small">{token ? <>Token created {when(token.created)}{token.last_used ? `, last used ${when(token.last_used)}` : ', never used'}</> : 'No token yet.'}</span>
                <button className="small" onClick={rotate}>{token ? 'Rotate' : 'Create token'}</button>
                {token && <button className="small" onClick={revoke}>Revoke</button>}
              </div>
              {shown && <div className="warn small">Copy the token now; it is not shown again: <code className="break">{shown}</code></div>}
            </>
          )}
          <pre className="code small">{example}</pre>
          <div><button className="small" onClick={async () => { setCopied(await copy(example)); window.setTimeout(() => setCopied(false), 1500) }}>{copied ? 'Copied ✓' : 'Copy curl'}</button></div>
          <p className="muted small">Or with a login/API token: <code>POST /api/job-defs/{jd.id || '<id>'}/run</code>. Header <code>X-Proxer-Token</code> or <code>?token=</code>; rate-limited.</p>
        </div>
      )}
    </Card>
  )
}

const ON: NotifyOn[] = ['failure', 'success', 'always']

function NotifyOnChecks({ on, onChange }: { on: NotifyOn[]; onChange: (on: NotifyOn[]) => void }) {
  return ON.map((k) => (
    <label key={k} className="check"><input type="checkbox" checked={on.includes(k)} onChange={(e) => onChange(ON.filter((x) => (x === k ? e.target.checked : on.includes(x))))} /> {k}</label>
  ))
}

function NotifyCard({ jd, set }: CardProps) {
  const d = jd.notify.discord
  const picked = jd.notify.channels
  const [hooks, setHooks] = useState<{ name: string; description: string }[]>([])
  const [channels, setChannels] = useState<string[]>([])
  const [msg, setMsg] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = () => api.webhooks().then(setHooks).catch(() => {})
  useEffect(() => { load(); api.settings().then((s) => setChannels(s.notifications.map((c) => c.name))).catch(() => {}) }, [])
  const put = (patch: Partial<NonNullable<typeof d>> | null) =>
    set({ notify: { ...jd.notify, discord: patch === null ? null : { webhook_secret: '', on: ['failure'], mention: null, ...(d ?? {}), ...patch } } })
  const putChannel = (channel: string, on: NotifyOn[] | null) =>
    set({ notify: { ...jd.notify, channels: on === null ? picked.filter((c) => c.channel !== channel) : picked.some((c) => c.channel === channel) ? picked.map((c) => (c.channel === channel ? { ...c, on } : c)) : [...picked, { channel, on }] } })
  const test = async () => {
    setError(null); setMsg(null)
    try { await api.testWebhook(d!.webhook_secret, d!.mention); setMsg('Test message sent ✓') } catch (e) { setError((e as Error).message) }
  }
  const names = [...channels, ...picked.map((c) => c.channel).filter((n) => !channels.includes(n))]
  return (
    <Card title="Notifications">
      <ErrorBox error={error} />
      <p className="muted small">Where the end of a run of this job is told.</p>
      {names.length === 0 && <p className="muted small">The channels from <a href="#/notifications">Notifications</a> (Discord, ntfy, e-mail, webhook) appear here once there is one.</p>}
      {names.map((n) => {
        const c = picked.find((x) => x.channel === n)
        return (
          <div key={n} className="row gap center wrap">
            <label className="check"><input type="checkbox" checked={!!c} onChange={(e) => putChannel(n, e.target.checked ? ['failure'] : null)} /> <strong>{n}</strong></label>
            {c && <NotifyOnChecks on={c.on} onChange={(on) => putChannel(n, on)} />}
            {channels.length > 0 && !channels.includes(n) && <span className="bad-text small">no longer in the settings</span>}
          </div>
        )
      })}
      <label className="check"><input type="checkbox" checked={!!d} onChange={(e) => put(e.target.checked ? {} : null)} /> A Discord webhook just for this job</label>
      {d && (
        <div className="stack tight" style={{ marginTop: 10 }}>
          <WebhookPicker kind="discord" value={d.webhook_secret} hooks={hooks.map((h) => h.name)} suggest={jd.id || 'alerts'} onStored={load} onChange={(webhook_secret) => put({ webhook_secret })} />
          <div className="row gap center wrap">
            <span className="field-label">Notify on</span>
            <NotifyOnChecks on={d.on} onChange={(on) => put({ on })} />
          </div>
          <Field label="Mention (optional)" hint="@here, @everyone, <@user id> or <@&role id>"><input value={d.mention ?? ''} onChange={(e) => put({ mention: e.target.value || null })} /></Field>
          <div className="row gap center"><button className="small" disabled={!d.webhook_secret} onClick={test}>Send test notification</button>{msg && <span className="ok-text small">{msg}</span>}</div>
        </div>
      )}
    </Card>
  )
}

function ParamsCard({ jd, set }: CardProps) {
  const entries = Object.entries(jd.params)
  const [newName, setNewName] = useState('')
  const put = (params: JobDef['params']) => set({ params })
  return (
    <Card title="Parameters">
      <p className="muted small">Variables a run can set (UI, API, webhook body <code>{'{"params": {...}}'}</code>). Use them as <code>{'${name}'}</code> in module inputs and options. Only declared names are accepted.</p>
      {entries.map(([k, p]) => (
        <div key={k} className="row gap center">
          <code>{k}</code>
          <Field label="Default"><input value={String(p.default ?? '')} onChange={(e) => put({ ...jd.params, [k]: { ...p, default: e.target.value } })} /></Field>
          <Field label="Description"><input value={p.description} onChange={(e) => put({ ...jd.params, [k]: { ...p, description: e.target.value } })} /></Field>
          <button className="small" onClick={() => { const n = { ...jd.params }; delete n[k]; put(n) }}>Remove</button>
        </div>
      ))}
      <div className="row gap center">
        <input placeholder="name, e.g. version" value={newName} onChange={(e) => setNewName(e.target.value.toLowerCase())} />
        <button className="small" disabled={!/^[a-z_][a-z0-9_]*$/.test(newName) || newName in jd.params} onClick={() => { put({ ...jd.params, [newName]: { description: '', default: '' } }); setNewName('') }}>+ Add</button>
      </div>
    </Card>
  )
}
