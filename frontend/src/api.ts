import { age, forget, keep, kept, shared } from './answers'
import type { AiState, Chat, EnergyConfig, EnergyHistory, EnergyReport, SizingReport, EnergySensor, EnergySpan } from './types'
import type { Draft, StepOutput, Documentation, NotesFolder, NotesFolderStatus, NotesPlace, NotesFolderTest, RestorePreview, RestoreResult } from './types'
import type { AppOffers, AppOut, AppPreview, AppSetDetail, AppSetOut, AppSpec, AppsReport, ImageUpdate } from './types'
import type { DnsMachinesOpts, DnsRecordOpts, PipelineStep, ProxyHostOpts } from './types'
import type { MachineAccess, MachineGroup, OidcConfig, OidcStatus, OnePasswordLook, OnePasswordStatus, OnePasswordVault, SecretApproval, Usage, UsageKind } from './types'
import { noteSave } from './saveState'
import { runTitle } from './runWords'
import type { AuditArea, AuditPage, ChannelStatus, CommitDetail, NotifyChannel, NotifyEventInfo, SummaryReport, TelegramChat, PendingCommit, UpdateRun, UpdateStatus,
  ApiToken, AuthStatus, Connection, DashboardConfig, DashboardLink, DashboardReport, SharedDashboard, TokenScope, Baseline, Check, Commit, ContainerTemplates, Drift, HostPreview, HostScope, Image, ImageOut, Info, Job, LogLevel, Logs,
  ForeignGuests, ImportCandidate, ImportEntry, PlanPreview, JobAction, JobDef, JobDefOut, JobFull, Module, ModuleCheck,
  ModuleDetail, ModuleSpec, NodesInfo, Rollout, VulnReport, CheckRow, ScheduleRow, ServiceReport, SpaceReport, NeedsReport, MapReport, WhatRuns, Settings, StatusReport, StepTypes, UpdateReport, Variables, VM, VMDraft, VMOut, RenameResult,
  SecretAudit, SecretIn, SecretKind, SecretMeta, SecretValue,
  Certificate, CertificateOut, NextAddress, Subnet, SubnetList, SubnetOut, EnvIn, EnvSubjects, Me, SecretEnv, User, UserRole,
  Integration, IntegrationDetail, IntegrationOut, IntegrationTest, IntegrationType,
  Host, HostAnalysis, HostImport, HostList, HostOut, MachineRef,
  BackupOverview, ProxmoxJobs, BackupServer, BackupSetup, BackupSetupIn, NasDetail, NasFolder, NasOverview, NasShareOffers, NasUpdate, OwnBackup, RestoreLook, RestoreTest, RestoreTestList, NasShareKind, ProxyDetail, ProxyImportEntry, ProxyNotImported, ProxyOptions,
  HubAppSetPreview, HubCatalog, HubImageAdded, HubImageDetail, HubInstallResult, HubPreview, HubUpdateResult, HubUpdates,
} from './types'
import type { Deletion, GitRemoteStatus, GitRemoteTest, OpenChanges, OwnConfig, States, WebCertInfo } from './types'

/** Only whether the AI mode is on: the side bar follows this answer, whoever asked. */
export const AI_SWITCH = '/api/ai?check=false'

export type ModuleBody = { spec?: ModuleSpec; yaml?: string; templates?: Record<string, string>; files?: Record<string, string> }

/** Fired when the API answers 401 while the app is in use: the app shows the login dialog on top of the page. */
export const UNAUTHORIZED = 'proxer:unauthorized'

/**
 * The session gate. It closes with the first 401 and opens again when the user has signed in
 * (sessionRestored). While it is closed, GET requests wait and are then sent (again), one per URL however
 * often a polling page asks. Everything else fails with a 401 error and is never repeated here: the user
 * presses Save (or Run, Delete, ...) again.
 */
let gate: { opened: Promise<void>; open: () => void } | null = null
const waiting = new Map<string, Promise<unknown>>()

function closeGate() {
  if (gate) return
  let open = () => {}
  const opened = new Promise<void>((resolve) => { open = resolve })
  gate = { opened, open }
  window.dispatchEvent(new Event(UNAUTHORIZED))
}

function afterLogin<T>(url: string, blob: boolean): Promise<T> {
  let w = waiting.get(url)
  if (!w) {
    w = gate!.opened.then(() => send<T>('GET', url, undefined, blob))
    waiting.set(url, w)
  }
  return w as Promise<T>
}

/** The user signed in again (as the same user): send the waiting GET requests. */
export function sessionRestored() {
  const g = gate
  gate = null
  waiting.clear()
  g?.open()
}

/** Calls that answer 401 for other reasons than an expired session (a wrong password) or need no session. */
const ownAuth = (url: string) => ['/api/auth/login', '/api/auth/logout', '/api/auth/status'].includes(url)
export const SESSION_EXPIRED = 'Your session has expired, so this was not done. Sign in again, then repeat it.'

/** An API error. `job`: the run that is in the way when the answer was 409 "another job is still running". */
export class ApiError extends Error {
  status: number
  job?: { id: string; action: string; target: string | null }
  /** What still names a module the hub refused to remove (409 of DELETE /api/hub/modules/{id}): vm:<name>, host:<name>, baseline, job:<id>, image:<id>. */
  usedBy?: string[]
  constructor(message: string, status: number) { super(message); this.status = status }
}

/** A POST that only calculates something. The exact routes: a machine may be called `preview`. */
const DRY = /^\/api\/(preview|(images|cron|plan|apps|import\/vms|hosts\/[^/]+|integrations\/[^/]+\/proxy\/import)\/preview|apps\/offers)$/
const isDry = (method: string, url: string) => (method === 'POST' && DRY.test(url)) || url.startsWith('/api/drafts/')

/** Starts that have no answer yet, by address and body. */
const starting = new Map<string, Promise<Job>>()
/** Starts a run. A second press of the button before the answer is the same start, not a second run in the queue. */
function start(url: string, body: unknown): Promise<Job> {
  const key = `${url} ${JSON.stringify(body)}`
  const going = starting.get(key)
  if (going) return going
  const job = req<Job>('POST', url, body).finally(() => starting.delete(key))
  starting.set(key, job)
  return job
}

/** Several parts of a page asking for the same list at once share one request. */
async function req<T>(method: string, url: string, body?: unknown, blob = false): Promise<T> {
  if (method !== 'GET') {
    try { return await send<T>(method, url, body, blob) } finally { if (!isDry(method, url)) forget() }
  }
  if (!kept(url)) return send<T>(method, url, body, blob)
  return shared(url, () => send<T>(method, url))
}

/** `blob`: the answer is a file, not JSON. */
async function send<T>(method: string, url: string, body?: unknown, blob = false): Promise<T> {
  const session = !ownAuth(url), before = age()
  if (session && gate && method === 'GET') return afterLogin<T>(url, blob)
  // a form (a file upload) goes out as multipart: the browser writes the Content-Type with its boundary
  const form = body instanceof FormData
  const res = await fetch(url, {
    method,
    headers: body && !form ? { 'Content-Type': 'application/json' } : undefined,
    body: form ? body : body ? JSON.stringify(body) : undefined,
  })
  if (res.status === 401 && session) {
    closeGate()
    if (method === 'GET') return afterLogin<T>(url, blob)
    throw new ApiError(SESSION_EXPIRED, 401)
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    let job: ApiError['job']
    let usedBy: string[] | undefined
    try {
      const data = await res.json()
      if (typeof data.detail === 'string') msg = data.detail
      else if (Array.isArray(data.detail))
        msg = data.detail.map((d: { loc: string[]; msg: string }) => `${d.loc.slice(1).join('.')}: ${d.msg}`).join('; ')
      if (res.status === 409 && data.job?.id) job = data.job
      if (res.status === 409 && Array.isArray(data.used_by)) usedBy = data.used_by.map(String)
    } catch { /* not json */ }
    if (res.status === 403) {
      const role = /^your role '(\w+)'/.exec(msg)?.[1]
      if (role) msg = `Your role (${role}) may not do this. (${msg})`
    }
    // "[run <id>]" is turned into a link to that run by <ErrorBox> / <ErrorText>
    if (job) msg = `Another run is still going: ${runTitle(job)}. Wait for it or cancel it. [run ${job.id}]`
    const err = new ApiError(msg, res.status)
    err.job = job
    err.usedBy = usedBy
    throw err
  }
  noteSave(res.headers)
  if (method === 'GET' && kept(url)) return keep<T>(url, await res.text(), before)
  return blob ? res.blob() as Promise<T> : res.json()
}

export const api = {
  authStatus: () => req<AuthStatus>('GET', '/api/auth/status'),
  login: (username: string, password: string) => req<{ ok: boolean; user: string }>('POST', '/api/auth/login', { username: username || 'admin', password }),
  me: () => req<Me>('GET', '/api/auth/me'),
  users: () => req<User[]>('GET', '/api/users'),
  createUser: (name: string, password: string, role: UserRole, display_name = '') =>
    req<User>('POST', '/api/users', { name, password, role, display_name }),
  updateUser: (name: string, body: { role?: UserRole; disabled?: boolean; display_name?: string; password?: string }) =>
    req<User>('PUT', `/api/users/${encodeURIComponent(name)}`, body),
  deleteUser: (name: string) => req<{ ok: boolean }>('DELETE', `/api/users/${encodeURIComponent(name)}`),
  oidc: () => req<OidcStatus>('GET', '/api/oidc'),
  saveOidc: (c: OidcConfig & { client_secret?: string }) => req<OidcStatus>('PUT', '/api/oidc', c),
  testOidc: (c: OidcConfig & { client_secret?: string }) => req<{ ok: boolean; detail: string }>('POST', '/api/oidc/test', c),
  deleteOidc: () => req<{ ok: boolean }>('DELETE', '/api/oidc'),
  machineGroups: () => req<MachineAccess>('GET', '/api/machine-groups'),
  saveMachineGroup: ({ id, ...body }: MachineGroup) => req<MachineAccess>('PUT', `/api/machine-groups/${encodeURIComponent(id)}`, body),
  deleteMachineGroup: (id: string) => req<MachineAccess>('DELETE', `/api/machine-groups/${encodeURIComponent(id)}`),
  limitMachines: (subject: string, limited: boolean) => req<MachineAccess>('POST', '/api/machine-groups/limit', { subject, limited }),
  secretEnvs: () => req<SecretEnv[]>('GET', '/api/secret-envs'),
  envSubjects: () => req<EnvSubjects>('GET', '/api/secret-envs/subjects'),
  createEnv: (body: EnvIn) => req<SecretEnv>('POST', '/api/secret-envs', body),
  saveEnv: (id: string, body: EnvIn) => req<SecretEnv>('PUT', `/api/secret-envs/${encodeURIComponent(id)}`, body),
  envUses: (id: string) => req<{ uses: { kind: string; id: string }[] }>('GET', `/api/secret-envs/${encodeURIComponent(id)}/uses`),
  deleteEnv: (id: string) => req<{ ok: boolean }>('DELETE', `/api/secret-envs/${encodeURIComponent(id)}`),
  // the hub (docs/hub.md)
  hub: () => req<HubCatalog>('GET', '/api/hub'),
  /** Fetches every index now, then answers the catalog. */
  hubRefresh: () => req<HubCatalog>('POST', '/api/hub/refresh', {}),
  hubUpdates: () => req<HubUpdates>('GET', '/api/hub/updates'),
  /** One version (default: the latest) before it is installed: steps, commands on guests, files with their diff. */
  hubModule: (id: string, version?: string) =>
    req<HubPreview>('GET', `/api/hub/modules/${encodeURIComponent(id)}${version ? `?version=${encodeURIComponent(version)}` : ''}`),
  hubInstall: (id: string, version?: string) =>
    req<HubInstallResult>('POST', `/api/hub/modules/${encodeURIComponent(id)}/install`, version ? { version } : {}),
  /** `mode` is required for a module changed here: `replace` drops the changes, `keep` leaves the files alone. */
  hubUpdate: (id: string, body: { version?: string; mode?: 'replace' | 'keep' } = {}) =>
    req<HubUpdateResult>('POST', `/api/hub/modules/${encodeURIComponent(id)}/update`, body),
  /** 409 while something still names the module: the error carries `usedBy`. */
  hubRemove: (id: string) => req<{ removed: string; commit: string; warnings: string[] }>('DELETE', `/api/hub/modules/${encodeURIComponent(id)}`),
  /** `images`: add the set's images too. `baseline`: put its modules into the baseline. */
  hubInstallSet: (id: string, opts: { images?: boolean; baseline?: boolean } = {}) =>
    req<HubInstallResult>('POST', `/api/hub/sets/${encodeURIComponent(id)}/install`, { images: !!opts.images, baseline: !!opts.baseline }),
  hubAppSet: (id: string) => req<HubAppSetPreview>('GET', `/api/hub/app-sets/${encodeURIComponent(id)}`),
  hubInstallAppSet: (id: string, version: string, replace = false) =>
    req<{ id: string; version: string; commit: string }>('POST', `/api/hub/app-sets/${encodeURIComponent(id)}/install`, { version, replace }),
  hubImage: (id: string) => req<HubImageDetail>('GET', `/api/hub/images/${encodeURIComponent(id)}`),
  /** `asDefault`: make it the default image when none is set; `default` in the answer says whether it is now. */
  hubAddImage: (id: string, asDefault = false) =>
    req<HubImageAdded>('POST', `/api/hub/images/${encodeURIComponent(id)}/add`, asDefault ? { default: true } : {}),
  hubUpdateImage: (id: string, mode?: 'replace' | 'keep') =>
    req<HubUpdateResult>('POST', `/api/hub/images/${encodeURIComponent(id)}/update`, mode ? { mode } : {}),
  /** The archive (.tar.gz) of a module or an app from this computer; `replace` overwrites the one that is there. */
  hubUpload: (file: File, replace = false) => {
    const form = new FormData()
    form.append('file', file)
    return req<HubInstallResult>('POST', `/api/hub/upload${replace ? '?replace=true' : ''}`, form)
  },
  imagePreview: (img: Image) => req<{ vendor_data: string }>('POST', '/api/images/preview', img),
  logout: () => req<{ ok: boolean }>('POST', '/api/auth/logout', {}),
  changePassword: (current: string, next: string, revokeTokens = false) =>
    req<{ ok: boolean; tokens_revoked: number }>('POST', '/api/auth/password', { current, new: next, revoke_tokens: revokeTokens }),
  info: () => req<Info>('GET', '/api/info'),
  modules: () => req<Module[]>('GET', '/api/modules'),
  module: (id: string) => req<ModuleDetail>('GET', `/api/modules/${encodeURIComponent(id)}`),
  stepTypes: () => req<StepTypes>('GET', '/api/step-types'),
  validateModule: (body: ModuleBody) => req<ModuleCheck>('POST', '/api/modules/validate', body),
  /** ``create``: a new module (or a duplicate); the API answers 409 when the id is taken. */
  saveModule: (id: string, body: ModuleBody, create = false) =>
    req<ModuleDetail>('PUT', `/api/modules/${encodeURIComponent(id)}${create ? '?create=true' : ''}`, body),
  deleteModule: (id: string) => req<{ ok: boolean; note: string; warnings: string[] }>('DELETE', `/api/modules/${encodeURIComponent(id)}`),
  baseline: () => req<{ baseline: Baseline; secrets_set: string[] }>('GET', '/api/baseline'),
  saveBaseline: (b: Baseline) => req<{ baseline: Baseline; secrets_set: string[] }>('PUT', '/api/baseline', b),
  settings: () => req<Settings>('GET', '/api/settings'),
  saveSettings: (s: Settings) => req<Settings>('PUT', '/api/settings', s),
  vms: () => req<VMOut[]>('GET', '/api/vms'),
  vm: (name: string, live = false) => req<VMOut>('GET', `/api/vms/${encodeURIComponent(name)}${live ? '?live=true' : ''}`),
  saveVm: (vm: VM) => req<VMOut>('PUT', `/api/vms/${encodeURIComponent(vm.name)}`, vm),
  /** create only: 409 when a machine with that name exists */
  createVm: (vm: VM) => req<VMOut>('POST', '/api/vms', vm),
  /** A draft for another machine like this one, and what it leaves out. Saves nothing. */
  copyVm: (name: string) => req<{ vm: VMDraft; notes: string[] }>('GET', `/api/vms/${encodeURIComponent(name)}/copy`),
  /** Also for physical hosts. The run brings the name to Proxmox and the DNS servers. */
  renameMachine: (name: string, to: string) => req<RenameResult>('POST', `/api/machines/${encodeURIComponent(name)}/rename`, { name: to }),
  tagMachines: (machines: string[], add: string[], remove: string[]) => req<{ changed: string[] }>('POST', '/api/machines/tags', { machines, add, remove }),
  deleteVm: (name: string) => req<{ ok: boolean; note?: string }>('DELETE', `/api/vms/${encodeURIComponent(name)}`),
  hosts: () => req<HostList>('GET', '/api/hosts'),
  host: (name: string) => req<HostOut>('GET', `/api/hosts/${encodeURIComponent(name)}`),
  /** create only: 409 when a VM or a host with that name exists */
  createHost: (h: Host) => req<HostOut>('POST', '/api/hosts', h),
  saveHost: (h: Host) => req<HostOut>('PUT', `/api/hosts/${encodeURIComponent(h.name)}`, h),
  deleteHost: (name: string) => req<{ ok: boolean; note?: string }>('DELETE', `/api/hosts/${encodeURIComponent(name)}`),
  previewHost: (h: Host) => req<Record<string, string>>('POST', `/api/hosts/${encodeURIComponent(h.name)}/preview`, h),
  hostBootstrap: (name: string) => req<Blob>('GET', `/api/hosts/${encodeURIComponent(name)}/bootstrap`, undefined, true),
  checkHost: (name: string) => req<HostOut>('POST', `/api/hosts/${encodeURIComponent(name)}/check`, {}),
  forgetHostKey: (name: string) => req<HostOut>('POST', `/api/hosts/${encodeURIComponent(name)}/forget-key`, { confirm: true }),
  hostAnalysis: (name: string) => req<HostAnalysis | { analyzed: null }>('GET', `/api/hosts/${encodeURIComponent(name)}/analysis`),
  /** Reads the applications on the host over SSH. Only ever call this from a button. */
  analyzeHost: (name: string) => req<HostAnalysis>('POST', `/api/hosts/${encodeURIComponent(name)}/analyze`, {}),
  importHostApps: (name: string, modules: string[], stacks: string[]) =>
    req<HostOut & { imported: HostImport }>('POST', `/api/hosts/${encodeURIComponent(name)}/import`, { modules, stacks, confirm: true }),
  /** Everything modules, updates, job scopes and DNS work on: the VMs, then the physical hosts. */
  machines: async (): Promise<MachineRef[]> => {
    const [vms, { hosts }] = await Promise.all([api.vms(), api.hosts()])
    return [
      ...vms.map(({ vm, address, modules_effective: m }) => ({ kind: 'vm' as const, name: vm.name, tags: vm.tags, address, modules: m?.map((x) => x.id), on_proxmox: !!vm.vmid })),
      ...hosts.map(({ host, connection, modules_effective: m }) => ({ kind: 'host' as const, name: host.name, tags: host.tags, address: host.address, modules: m?.map((x) => x.id), kernel: connection?.facts?.kernel })),
    ]
  },
  status: () => req<StatusReport>('GET', '/api/status'),
  vmStatus: (name: string) => req<StatusReport>('GET', `/api/vms/${encodeURIComponent(name)}/status`),
  checkProxmox: () => req<{ ok: boolean; error?: string; version?: string; release?: string }>('GET', '/api/proxmox/check'),
  doctor: () => req<Check[]>('GET', '/api/doctor'),
  /** Read-only. lookup: also ask the repository for its releases (the server keeps the answer for ten minutes). */
  updateStatus: (lookup = false) => req<UpdateStatus>('GET', `/api/update${lookup ? '?lookup=true' : ''}`),
  /** Starts the update of Proxer itself. `seen`: the mark of the breaking changes that were shown. */
  startUpdate: (version: string, seen: string, accept_breaking: boolean) => req<UpdateRun>('POST', '/api/update/start', { version, seen, accept_breaking }),
  updateRun: () => req<UpdateRun>('GET', '/api/update/run'),
  preview: (vm: VM) => req<Record<string, string>>('POST', '/api/preview', vm),
  files: () => req<string[]>('GET', '/api/files'),
  file: (path: string) => req<{ path: string; content: string }>('GET', `/api/files/content?path=${encodeURIComponent(path)}`),
  /** `path`: only the commits that changed this file */
  history: (path?: string) => req<Commit[]>('GET', `/api/history${path ? `?path=${encodeURIComponent(path)}` : ''}`),
  commit: (hash: string) => req<CommitDetail>('GET', `/api/history/${encodeURIComponent(hash)}`),
  historyPending: () => req<PendingCommit[]>('GET', '/api/history/pending'),
  restorePreview: (hash: string, path: string) => req<RestorePreview>('GET', `/api/history/${encodeURIComponent(hash)}/restore?path=${encodeURIComponent(path)}`),
  restoreVersion: (hash: string, path: string) => req<RestoreResult>('POST', `/api/history/${encodeURIComponent(hash)}/restore`, { path }),
  logs: (level: LogLevel, after = 0, q = '') =>
    req<Logs>('GET', `/api/logs?level=${level}&after=${after}&limit=2000${q ? `&q=${encodeURIComponent(q)}` : ''}`),
  audit: (f: { q?: string; actor?: string; area?: AuditArea | ''; before?: string } = {}) =>
    req<AuditPage>('GET', `/api/audit?${new URLSearchParams(Object.entries({ limit: '100', ...f }).filter(([, v]) => v))}`),
  jobs: () => req<Job[]>('GET', '/api/jobs'),
  job: (id: string) => req<JobFull>('GET', `/api/jobs/${id}`),
  /** The starts from a button: while another run is going the new one waits (`waiting`), it is not refused. 409 only when the queue is full. */
  startJob: (action: JobAction, target?: string | null, options?: Record<string, unknown>) =>
    start('/api/jobs', { action, target: target ?? null, options: options ?? {}, queue: true }),
  /** `waiting`: only take it out of the queue; 409 when it has started meanwhile. */
  jobOutput: (id: string, n: number) => req<StepOutput>('GET', `/api/jobs/${id}/output/${n}`),
  cancelJob: (id: string, how: { waiting?: boolean; now?: boolean } = {}) => req<{ ok: boolean }>('POST', `/api/jobs/${id}/cancel`, how),
  rerunJob: (id: string) => start(`/api/jobs/${id}/rerun`, { queue: true }),
  jobDefs: () => req<{ jobs: JobDefOut[]; broken: Record<string, string> }>('GET', '/api/job-defs'),
  usage: (kind: UsageKind, id: string) => req<Usage>('GET', `/api/usage/${kind}/${encodeURIComponent(id)}`),
  jobDef: (id: string) => req<JobDefOut>('GET', `/api/job-defs/${encodeURIComponent(id)}`),
  saveJobDef: (jd: JobDef, create = false) => req<JobDefOut>('PUT', `/api/job-defs/${encodeURIComponent(jd.id)}${create ? '?create=true' : ''}`, jd),
  deleteJobDef: (id: string) => req<{ ok: boolean }>('DELETE', `/api/job-defs/${encodeURIComponent(id)}`),
  runJobDef: (id: string, params: Record<string, unknown> = {}) => start(`/api/job-defs/${encodeURIComponent(id)}/run`, { params, queue: true }),
  previewHosts: (scope: HostScope) => req<HostPreview>('POST', '/api/job-defs/preview-hosts', scope),
  rotateJobToken: (id: string) => req<{ token: string; created: number }>('POST', `/api/job-defs/${encodeURIComponent(id)}/token`, {}),
  revokeJobToken: (id: string) => req<{ ok: boolean }>('DELETE', `/api/job-defs/${encodeURIComponent(id)}/token`),
  cronPreview: (cron: string) => req<{ error: string | null; next: number[] }>('POST', '/api/cron/preview', { cron }),
  webhooks: () => req<{ name: string; description: string }[]>('GET', '/api/discord/webhooks'),
  saveWebhook: (name: string, url: string) => req<{ ok: boolean; name: string }>('POST', '/api/discord/webhooks', { name, url }),
  states: () => req<States>('GET', '/api/states'),
  openChanges: () => req<OpenChanges>('GET', '/api/open-changes'),
  rollout: (vm?: string) => req<Rollout>('GET', `/api/rollout${vm ? `?vm=${encodeURIComponent(vm)}` : ''}`),
  serviceChecks: (history = false) => req<ServiceReport>('GET', `/api/service-checks${history ? '?history=true' : ''}`),
  drift: () => req<Drift>('GET', '/api/drift'),
  /** expected: the value on Proxmox the user saw (the item's `current`); 409 when Proxmox has another one by now */
  adopt: (vm: string, field: string, expected: unknown) => req<VMOut>('POST', '/api/drift/adopt', { vm, field, expected: expected ?? null }),
  planPreview: (vm: VM) => req<PlanPreview>('POST', '/api/plan/preview', vm),
  /** what is on Proxmox and not in the workspace */
  guests: () => req<ForeignGuests>('GET', '/api/guests'),
  linkAppliance: (vmid: number, body: { name: string; address: string | null; web: string | null }) => req<{ vm: VM; tagged: boolean }>('POST', `/api/guests/${vmid}/appliance`, body),
  importCandidates: () => req<{ vms: ImportCandidate[] }>('GET', '/api/import/vms'),
  importPreview: (vmids: number[], names: Record<number, string> = {}) =>
    req<{ vms: ImportEntry[] }>('POST', '/api/import/vms/preview', { vmids, names }),
  importVms: (vmids: number[], names: Record<number, string> = {}) =>
    req<{ imported: string[]; vms: ImportEntry[] }>('POST', '/api/import/vms', { vmids, names, confirm: true }),
  manageVm: (name: string, vmid: number) =>
    req<{ ok: boolean; vmid: number; tags: string[] }>('POST', `/api/vms/${encodeURIComponent(name)}/manage`, { vmid, confirm: true }),
  integrations: () => req<{ integrations: IntegrationOut[]; broken: Record<string, string> }>('GET', '/api/integrations'),
  /** with what depends on each */
  integrationUses: () => req<{ integrations: IntegrationOut[]; broken: Record<string, string> }>('GET', '/api/integrations?uses=true'),
  integrationTypes: () => req<IntegrationType[]>('GET', '/api/integrations/types'),
  integration: (id: string) => req<IntegrationDetail>('GET', `/api/integrations/${encodeURIComponent(id)}`),
  saveIntegration: (i: Integration, create = false) =>
    req<IntegrationDetail>('PUT', `/api/integrations/${encodeURIComponent(i.id)}${create ? '?create=true' : ''}`, i),
  deleteIntegration: (id: string) => req<{ ok: boolean; note?: string }>('DELETE', `/api/integrations/${encodeURIComponent(id)}`),
  /** Connection test: of the saved connection, or of `draft` (nothing is saved). */
  testIntegration: (id: string, draft?: Integration) =>
    req<IntegrationTest>('POST', `/api/integrations/${encodeURIComponent(id)}/test`, draft),
  adoptDnsRecord: (id: string, body: { name: string; type: string; expected: string }) =>
    req<IntegrationDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/dns/adopt`, body),
  changeJobStep: (id: string, step: PipelineStep, options: Record<string, unknown> | null) => req<{ job: JobDef | null }>('POST', `/api/job-defs/${encodeURIComponent(id)}/step`, { step, options }),
  addDnsRecord: (id: string, record: DnsRecordOpts) => req<IntegrationDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/dns/records`, record),
  addDnsMachines: (id: string, body: DnsMachinesOpts & { hosts: HostScope }) => req<IntegrationDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/dns/machines`, body),
  dnsToJob: (id: string) => req<IntegrationDetail & { job: string; moved: number }>('POST', `/api/integrations/${encodeURIComponent(id)}/dns/to-job`),
  addProxyHost: (id: string, host: ProxyHostOpts) => req<ProxyDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/proxy/hosts`, host),
  proxyToJob: (id: string) => req<ProxyDetail & { job: string; moved: number }>('POST', `/api/integrations/${encodeURIComponent(id)}/proxy/to-job`),
  proxy: (id: string) => req<ProxyDetail>('GET', `/api/integrations/${encodeURIComponent(id)}/proxy`),
  proxyOptions: (id: string) => req<ProxyOptions>('GET', `/api/integrations/${encodeURIComponent(id)}/proxy/options`),
  adoptProxyHost: (id: string, body: { host_id: number; domains: string[] }) =>
    req<ProxyDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/proxy/adopt`, body),
  proxyImportCandidates: (id: string) =>
    req<{ hosts: ProxyImportEntry[]; not_imported: ProxyNotImported[] }>('GET', `/api/integrations/${encodeURIComponent(id)}/proxy/import`),
  proxyImportPreview: (id: string, host_ids: number[]) =>
    req<{ hosts: ProxyImportEntry[] }>('POST', `/api/integrations/${encodeURIComponent(id)}/proxy/import/preview`, { host_ids }),
  apps: () => req<AppsReport>('GET', '/api/apps'),
  app: (id: string) => req<AppOut>('GET', `/api/apps/${encodeURIComponent(id)}`),
  /** What a form of a new machine or app holds, kept while it is filled in; passwords are left out by the server. */
  drafts: () => req<{ drafts: Draft[] }>('GET', '/api/drafts'),
  draft: (id: string) => req<Draft>('GET', `/api/drafts/${encodeURIComponent(id)}`),
  saveDraft: (id: string, kind: Draft['kind'], data: Record<string, unknown>) => req<Draft>('PUT', `/api/drafts/${encodeURIComponent(id)}`, { kind, data }),
  deleteDraft: (id: string) => req<{ ok: boolean }>('DELETE', `/api/drafts/${encodeURIComponent(id)}`),
  /** `new_machine`: one that is not there yet, made together with the app. */
  previewApp: (app: AppSpec & { new_machine?: VM | null }) => req<AppPreview>('POST', '/api/apps/preview', app),
  /** Modules the app needs come from the hub. `takeOver`: a DNS record or proxy host that has the address already becomes Proxer's. */
  /** `modules`: a new app takes the modules in `takes_over` of its preview from the machine's list, `drop`: the values it does not keep. */
  saveApp: (app: AppSpec, create: boolean, takeOver = false, modules: { drop: string[] } | null = null, newMachine: VM | null = null) =>
    req<AppOut & { warnings: string[] }>(create ? 'POST' : 'PUT', create ? '/api/apps' : `/api/apps/${encodeURIComponent(app.id)}`, { app, install_modules: true, take_over: takeOver, ...(modules && { take_over_modules: true, drop_values: modules.drop }), ...(newMachine && { new_machine: newMachine }) }),
  /** Only the file goes: what the app set up keeps running. The run app-remove takes it off the machine. */
  forgetApp: (id: string) => req<{ ok: boolean; note: string }>('DELETE', `/api/apps/${encodeURIComponent(id)}`),
  appOffers: (body: { set: string; version?: string; machine?: string; name?: string; new_machine?: VM }) => req<AppOffers>('POST', '/api/apps/offers', body),
  appSets: () => req<{ sets: AppSetOut[] }>('GET', '/api/app-sets'),
  appSet: (id: string, version = '') => req<AppSetDetail>('GET', `/api/app-sets/${encodeURIComponent(id)}${version ? `?version=${encodeURIComponent(version)}` : ''}`),
  /** One version leaves the workspace; refused while an app uses it. */
  deleteAppSet: (id: string, version: string) => req<{ ok: boolean }>('DELETE', `/api/app-sets/${encodeURIComponent(id)}?version=${encodeURIComponent(version)}`),
  /** Look at machines over SSH (reads only); null: every running VM and container. */
  survey: (machines: string[] | null) => req<{ machines: Record<string, unknown> }>('POST', '/api/survey', { machines }),
  backups: (fresh = false) => req<BackupOverview>('GET', `/api/backups${fresh ? '?fresh=true' : ''}`),
  syncBackupJobs: (enabled?: boolean) => req<ProxmoxJobs>('POST', '/api/backups/proxmox-jobs', enabled === undefined ? {} : { enabled }),
  backupServer: (id: string) => req<BackupServer>('GET', `/api/backups/servers/${encodeURIComponent(id)}`),
  /** What lets Proxer back up to a storage of Proxmox that it cannot see yet. */
  storageCommand: async (storage: string) => (await req<BackupSetup>('GET', `/api/backups/setup?storage=${encodeURIComponent(storage)}`)).storage_commands?.[storage] ?? '',
  backupSetup: () => req<BackupSetup>('GET', '/api/backups/setup'),
  createBackupSetup: (body: BackupSetupIn) =>
    req<{ id: string; machine: string; job: string; schedule_job: string }>('POST', '/api/backups/setup', body),
  restoreTests: () => req<RestoreTestList>('GET', '/api/restore-tests'),
  restoreTest: (id: string) => req<RestoreTest>('GET', `/api/restore-tests/${encodeURIComponent(id)}`),
  addRestoreNote: (id: string, text: string) => req<unknown>('POST', `/api/restore-tests/${encodeURIComponent(id)}/notes`, { text }),
  lookAtCopy: (id: string, body: { what: RestoreLook; name: string }) =>
    req<{ what: RestoreLook; text: string }>('POST', `/api/restore-tests/${encodeURIComponent(id)}/look`, body),
  finishRestoreTest: (id: string) => req<unknown>('POST', `/api/restore-tests/${encodeURIComponent(id)}/finish`),
  nas: (id: string) => req<NasDetail>('GET', `/api/integrations/${encodeURIComponent(id)}/nas`),
  nasOverview: (id: string) => req<NasOverview>('GET', `/api/integrations/${encodeURIComponent(id)}/nas/overview`),
  nasShares: (machine?: string) => req<NasShareOffers>('GET', `/api/nas-shares${machine ? `?machine=${encodeURIComponent(machine)}` : ''}`),
  shareWithMachines: (id: string, path: string, machines: string[]) => req<NasDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/nas/share`, { path, machines }),
  nasUpdates: (fresh = false) => req<{ nas: NasUpdate[] }>('GET', `/api/nas-updates${fresh ? '?fresh=true' : ''}`),
  ownConfig: () => req<OwnConfig>('GET', '/api/own-config'),
  saveOwnConfig: (values: Record<string, string | null>) => req<OwnConfig>('PUT', '/api/own-config', { values }),
  checkWebCertificate: (certificate: string, key: string) => req<{ info: WebCertInfo; warnings: string[] }>('POST', '/api/own-config/certificate/check', { certificate, key }),
  saveWebCertificate: (certificate: string, key: string) => req<OwnConfig>('POST', '/api/own-config/certificate', { certificate, key }),
  restartProxer: () => req<{ restarting: boolean }>('POST', '/api/own-config/restart'),
  ownBackup: () => req<OwnBackup>('GET', '/api/own-backup'),
  runOwnBackup: () => req<OwnBackup>('POST', '/api/own-backup/run'),
  setOwnBackupTarget: (body: { nas?: string; dataset?: string; nfs?: string; keep: number }) => req<OwnBackup & { apply: string | null }>('POST', '/api/own-backup/target', body),
  addNasFolder: (id: string, folder: NasFolder) => req<NasDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/nas/folder`, folder),
  nasToJob: (id: string) => req<NasDetail & { job: string; moved: number }>('POST', `/api/integrations/${encodeURIComponent(id)}/nas/to-job`),
  adoptNasItem: (id: string, body: { kind: NasShareKind; key: string; id: number | null }) =>
    req<NasDetail>('POST', `/api/integrations/${encodeURIComponent(id)}/nas/adopt`, body),
  proxyImport: (id: string, host_ids: number[]) =>
    req<{ imported: string[]; hosts: ProxyImportEntry[] }>('POST', `/api/integrations/${encodeURIComponent(id)}/proxy/import`, { host_ids, confirm: true }),
  subnets: () => req<SubnetList>('GET', '/api/subnets'),
  subnet: (id: string) => req<SubnetOut>('GET', `/api/subnets/${encodeURIComponent(id)}`),
  saveSubnet: (s: Subnet, create = false) => req<SubnetOut>('PUT', `/api/subnets/${encodeURIComponent(s.id)}${create ? '?create=true' : ''}`, s),
  deleteSubnet: (id: string) => req<{ ok: boolean }>('DELETE', `/api/subnets/${encodeURIComponent(id)}`),
  /** The next free address; `exclude`: addresses the form already holds. */
  nextAddress: (id: string, exclude: string[] = []) =>
    req<NextAddress>('GET', `/api/subnets/${encodeURIComponent(id)}/next${exclude.length ? `?exclude=${encodeURIComponent(exclude.join(','))}` : ''}`),
  reserveAddress: (id: string, note: string, address?: string) =>
    req<{ address: string }>('POST', `/api/subnets/${encodeURIComponent(id)}/reservations`, { note, address: address || null }),
  releaseAddress: (id: string, address: string) =>
    req<{ ok: boolean }>('DELETE', `/api/subnets/${encodeURIComponent(id)}/reservations/${encodeURIComponent(address)}`),
  scanSubnet: (id: string) => req<SubnetOut>('POST', `/api/subnets/${encodeURIComponent(id)}/scan`),
  certificates: () => req<{ certificates: CertificateOut[]; broken: Record<string, string> }>('GET', '/api/certificates'),
  certificate: (id: string) => req<CertificateOut>('GET', `/api/certificates/${encodeURIComponent(id)}`),
  saveCertificate: (c: Certificate, create = false) =>
    req<CertificateOut>('PUT', `/api/certificates/${encodeURIComponent(c.id)}${create ? '?create=true' : ''}`, c),
  deleteCertificate: (id: string) => req<{ ok: boolean; note?: string }>('DELETE', `/api/certificates/${encodeURIComponent(id)}`),
  images: () => req<{ error: string | null; images: ImageOut[] }>('GET', '/api/images'),
  saveImage: (img: Image) => req<Image>('PUT', `/api/images/${encodeURIComponent(img.id)}`, img),
  deleteImage: (id: string) => req<{ ok: boolean; note?: string }>('DELETE', `/api/images/${encodeURIComponent(id)}`),
  checks: () => req<{ checks: CheckRow[] }>('GET', '/api/checks'),
  schedules: () => req<ScheduleRow[]>('GET', '/api/schedules'),
  tokens: () => req<ApiToken[]>('GET', '/api/tokens'),
  createToken: (name: string, scope: TokenScope, expires_days: number | null, approve_deletes: boolean) =>
    req<{ name: string; token: string; scope: TokenScope }>('POST', '/api/tokens', { name, scope, expires_days, approve_deletes }),
  changeToken: (name: string, approve_deletes: boolean) => req<{ ok: boolean }>('PUT', `/api/tokens/${encodeURIComponent(name)}`, { approve_deletes }),
  deletions: () => req<Deletion[]>('GET', '/api/deletions'),
  decideDeletion: (what: 'approve' | 'reject', id: string) => req<Deletion>('POST', `/api/deletions/${encodeURIComponent(id)}/${what}`),
  notificationEvents: () => req<NotifyEventInfo[]>('GET', '/api/notifications/events'),
  notificationStatus: () => req<Record<string, ChannelStatus>>('GET', '/api/notifications/status'),
  testNotification: (channel: NotifyChannel) => req<{ ok: boolean }>('POST', '/api/notifications/test', { channel }),
  telegramChats: (secret: string) => req<{ chats: TelegramChat[] }>('POST', '/api/notifications/telegram/chats', { secret }),
  summary: (language: 'en' | 'de') => req<SummaryReport>('GET', `/api/summary?language=${language}`),
  sendSummary: () => req<{ channels: string[] }>('POST', '/api/summary/send'),
  connection: () => req<Connection>('GET', '/api/settings/connection'),
  gitRemote: () => req<GitRemoteStatus>('GET', '/api/git-remote'),
  testGitRemote: () => req<GitRemoteTest>('POST', '/api/git-remote/test'),
  syncGitRemote: () => req<GitRemoteStatus>('POST', '/api/git-remote/sync'),
  newGitRemoteKey: () => req<GitRemoteStatus>('POST', '/api/git-remote/key'),
  forgetGitRemoteHostKeys: () => req<GitRemoteStatus>('DELETE', '/api/git-remote/host-keys'),
  onepassword: () => req<OnePasswordStatus>('GET', '/api/onepassword'),
  checkOnePassword: (token: string | null) => req<{ vaults: OnePasswordVault[] }>('POST', '/api/onepassword/check', { token }),
  connectOnePassword: (body: { token: string | null; vault: string; shared: string | null }) => req<OnePasswordStatus>('PUT', '/api/onepassword', body),
  leaveOnePassword: () => req<OnePasswordStatus>('DELETE', '/api/onepassword'),
  syncOnePassword: () => req<OnePasswordStatus>('POST', '/api/onepassword/sync'),
  resolveOnePassword: (name: string, action: 'restore' | 'delete') => req<OnePasswordStatus>('POST', '/api/onepassword/resolve', { name, action }),
  onePasswordLooks: () => req<{ items: OnePasswordLook[] }>('GET', '/api/onepassword/tidy'),
  tidyOnePassword: (names: string[]) => req<OnePasswordStatus>('POST', '/api/onepassword/tidy', { names }),
  shareSecrets: (kind: 'secret' | 'owner' | 'env', key: string, shared: boolean | null) => req<OnePasswordStatus>('PUT', '/api/onepassword/sharing', { kind, key, shared }),
  revokeToken: (name: string) => req<{ ok: boolean }>('DELETE', `/api/tokens/${encodeURIComponent(name)}`),
  space: () => req<SpaceReport>('GET', '/api/space'),
  documentation: () => req<Documentation>('GET', '/api/documentation?text=true'),
  notesFolder: () => req<NotesFolderStatus>('GET', '/api/documentation/folder'),
  saveNotesFolder: (f: NotesFolder) => req<NotesFolderStatus>('PUT', '/api/documentation/folder', f),
  testNotesFolder: (p: NotesPlace) => req<NotesFolderTest>('POST', '/api/documentation/folder/test', p),
  newNotesKey: () => req<NotesFolderStatus>('POST', '/api/documentation/folder/key'),
  forgetNotesHostKeys: () => req<NotesFolderStatus>('DELETE', '/api/documentation/folder/host-keys'),
  writeNotesFolder: (again = false) => req<NotesFolderStatus>('POST', '/api/documentation/folder/write', { again }),
  choosePages: (paths: string[], keep: boolean) => req<NotesFolderStatus>('POST', '/api/documentation/folder/choice', { paths, keep }),
  documentationZip: () => req<Blob>('GET', '/api/documentation/zip', undefined, true),
  map: () => req<MapReport>('GET', '/api/map'),
  dashboard: () => req<DashboardReport>('GET', '/api/dashboard'),
  /** With what every kind of widget says, to pick from. */
  dashboardToEdit: () => req<DashboardReport>('GET', '/api/dashboard?all_widgets=true'),
  dashboardLogos: (q: string) => req<{ ready: boolean; names: string[] }>('GET', `/api/dashboard/logos?q=${encodeURIComponent(q)}`),
  saveDashboard: (d: DashboardConfig) => req<DashboardReport>('PUT', '/api/dashboard', d),
  dashboardLink: () => req<DashboardLink>('GET', '/api/dashboard/link'),
  makeDashboardLink: () => req<DashboardLink>('POST', '/api/dashboard/link'),
  endDashboardLink: () => req<{ ok: boolean }>('DELETE', '/api/dashboard/link'),
  /** The dashboard behind its lasting link: no session, so no login dialog when it is refused. */
  sharedDashboard: async (key: string): Promise<SharedDashboard> => {
    const res = await fetch('/api/kiosk', { headers: { 'X-Proxer-Kiosk': key }, credentials: 'omit', cache: 'no-store' })
    if (!res.ok) throw new ApiError(res.status === 401 ? 'This link does not work any more.' : `${res.status} ${res.statusText}`, res.status)
    return res.json()
  },
  /** A logo behind the lasting link, as an address for an image: an `<img>` cannot send the key itself. */
  sharedLogo: async (key: string, name: string): Promise<string> => {
    const res = await fetch(`/api/kiosk/logos/${name}`, { headers: { 'X-Proxer-Kiosk': key }, credentials: 'omit' })
    if (!res.ok) throw new ApiError(`${res.status} ${res.statusText}`, res.status)
    const blob = await res.blob()
    return new Promise((done, fail) => {
      const r = new FileReader()
      r.onload = () => done(String(r.result)); r.onerror = () => fail(r.error)
      r.readAsDataURL(blob)
    })
  },
  sizing: () => req<SizingReport>('GET', '/api/sizing'),
  setSizes: (machines: Record<string, { cores?: number; memory_mb?: number }>) => req<{ changed: string[] }>('POST', '/api/sizing', { machines }),
  energy: () => req<EnergyReport>('GET', '/api/energy'),
  energyHistory: (period: EnergySpan) => req<EnergyHistory>('GET', `/api/energy/history?period=${period}`),
  energyConfig: () => req<{ config: EnergyConfig; error: string | null }>('GET', '/api/energy/config'),
  saveEnergyConfig: (c: EnergyConfig) => req<{ config: EnergyConfig; error: string | null }>('PUT', '/api/energy/config', c),
  energySensors: (id: string) => req<{ id: string; sensors: EnergySensor[] }>('GET', `/api/integrations/${encodeURIComponent(id)}/energy/sensors`),
  whatRuns: (machine?: string) => req<WhatRuns>('GET', `/api/what-runs${machine ? `?machine=${encodeURIComponent(machine)}` : ''}`),
  needs: (fresh = false) => req<NeedsReport>('GET', `/api/needs${fresh ? '?fresh=true' : ''}`),
  ai: () => req<AiState>('GET', '/api/ai'),
  aiSwitch: () => req<AiState>('GET', AI_SWITCH),
  aiOn: () => req<AiState>('POST', '/api/ai/on'),
  aiOff: () => req<AiState>('POST', '/api/ai/off'),
  aiKeep: (keep: boolean) => req<AiState>('POST', '/api/ai/keep', { keep }),
  chatWarm: () => req<object>('POST', '/api/ai/chat/warm'),
  chat: () => req<Chat>('GET', '/api/ai/chat'),
  /** `alone`: the model gets the question without the one before it */
  chatSay: (text: string, alone = false) => req<Chat>('POST', '/api/ai/chat', { text, alone }),
  chatNew: () => req<Chat>('POST', '/api/ai/chat/new'),
  chatConfirm: (id: string, values: Record<string, string | number>, name = '') => req<Chat>('POST', `/api/ai/chat/cards/${id}/confirm`, { values, name }),
  chatForm: (id: string, values: Record<string, string | number>) => req<{ href: string }>('POST', `/api/ai/chat/cards/${id}/form`, { values }),
  chatDismiss: (id: string) => req<Chat>('POST', `/api/ai/chat/cards/${id}/dismiss`),
  nodes: () => req<NodesInfo>('GET', '/api/nodes'),
  containerTemplates: (node?: string | null) => req<ContainerTemplates>('GET', `/api/container-templates${node ? `?node=${encodeURIComponent(node)}` : ''}`),
  updates: () => req<{ vms: Record<string, UpdateReport> }>('GET', '/api/updates'),
  previewImageUpdate: (machine: string, container: string, tag: string) => req<ImageUpdate>('POST', '/api/image-updates/preview', { machine, container, tag }),
  saveImageUpdate: (machine: string, container: string, tag: string, place: ImageUpdate['place']) => req<ImageUpdate>('POST', '/api/image-updates', { machine, container, tag, place }),
  vulns: () => req<{ vms: Record<string, VulnReport> }>('GET', '/api/vulns'),
  secrets: () => req<SecretMeta[]>('GET', '/api/secrets'),
  secretApprovals: () => req<SecretApproval[]>('GET', '/api/secret-approvals'),
  decideSecretUse: (what: 'approve' | 'revoke', { place, module, secret, version }: SecretApproval) =>
    req<SecretApproval>('POST', `/api/secret-approvals/${what}`, { place, module, secret, version }),
  createSecret: (body: SecretIn) => req<SecretMeta>('POST', '/api/secrets', body),
  saveSecret: (name: string, body: SecretIn) => req<SecretMeta>('PUT', `/api/secrets/${secretPath(name)}`, body),
  deleteSecret: (name: string) => req<{ ok: boolean }>('DELETE', `/api/secrets/${secretPath(name)}`),
  revealSecret: (name: string) => req<SecretValue>('POST', `/api/secrets/${secretPath(name)}/reveal`, {}),
  generateSecret: (length = 32, charset = 'alnum', kind: SecretKind = 'password') =>
    req<{ value: string; fields?: Record<string, string> }>('POST', '/api/secrets/generate', { length, charset, kind }),
  secretsAudit: (name?: string) => req<SecretAudit[]>('GET', `/api/secrets/audit${name ? `?name=${encodeURIComponent(name)}` : ''}`),
  variables: () => req<Variables>('GET', '/api/variables'),
}

/** Vault names contain "/" as tree separators: encode each part, keep the slashes. */
const secretPath = (name: string) => name.split('/').map(encodeURIComponent).join('/')
