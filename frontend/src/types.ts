export type InputType = 'string' | 'text' | 'bool' | 'int' | 'list' | 'secret' | 'choice'
export type ModuleInput = {
  type: InputType; label: string; help: string; default: unknown; options: string[]; required: boolean
  placeholder?: string; min?: number | null; max?: number | null; pattern?: string
}
export type Port = { port: number; proto?: 'tcp' | 'udp'; label?: string }
export type StepInfo = {
  kind: string; label: string; main: string; when: string; loop: boolean; notify: string[]; register: string; guarded: boolean
  /** In words, only where one module is asked for (engine/explain.py): the sentence, what is checked first, the condition. */
  text?: string; check?: string; when_text?: string; when_clear?: boolean; each?: string; effects?: Effect[]
  params?: { key: string; value: string; default: boolean }[]; source?: string | null; inputs?: string[]; sensitive?: boolean
}
/** One thing a module changes on a machine. In the texts, ‹…› stands for what is set per machine and `…` for an expression. */
export type Effect = {
  kind: 'package' | 'repository' | 'file' | 'folder' | 'service' | 'user' | 'container' | 'command' | 'requirement'
  name: string; does: string; when: string; otherwise?: string; either?: boolean; steps: number[]
}
/** Where an input goes: numbers of the steps, names of the handlers and service checks, and whether the removal reads it. */
export type InputUse = { steps: number[]; handlers: string[]; checks: string[]; remove: boolean }
/** A step as written in module.yaml: one step type key plus the common keys. */
export type RawStep = Record<string, unknown>
export type ModuleSpec = {
  id: string; name: string; description?: string; notes?: string; category?: string; icon?: string; homepage?: string
  version?: number | string; min_proxer?: string; os?: string[]; requires?: string[]; conflicts?: string[]; order?: number; ports?: Port[]
  inputs?: Record<string, ModuleInput>; steps?: RawStep[]; handlers?: Record<string, RawStep>; checks?: RawStep[]
  /** the input that tells several copies on one machine apart; the steps that take the module off a machine */
  instances?: string; remove?: RawStep[]
}
export type Module = {
  id: string; name: string; description: string; notes: string; category: string; icon: string; homepage: string
  version: number | string; min_proxer?: string; os: string[]; requires: string[]; conflicts: string[]; order: number; ports: Port[]
  inputs: Record<string, ModuleInput>; steps: string[]; step_info: StepInfo[]; handlers: Record<string, StepInfo>
  /** what it changes on a machine, read from its steps */
  effects?: Effect[]
  /** the service checks as written in module.yaml: http, tcp, service or command plus options */
  checks?: RawStep[]
  /** the input that tells several copies on one machine apart ('' = one copy only) */
  instances?: string
  /** labels of the steps that take the module off a machine (none = Proxer cannot remove it) */
  remove?: string[]
  /** always 'workspace' since the hub: no module ships inside Proxer; where it came from is `hub` */
  source: 'workspace'; errors: string[]
  /** keys of module.yaml that nothing reads */
  warnings?: string[]
  used_by: string[]; in_baseline: boolean; drift_on: string[]; overrides: boolean
  /** Where the module comes from and whether the hub has a newer version (docs/hub.md). */
  hub?: ModuleHub
} & Helper
/** Modules Proxer adds to a database server for an app. `helper_for`: this is one, for these servers; `helper`: the one of this server. */
export type Helper = { helper_for?: string[]; helper?: string | null }
/** `hub`: from the hub, unchanged. `modified`: from the hub, changed here. `own`: written here. */
export type HubState = 'hub' | 'modified' | 'own'
export type ModuleHub = { state: HubState; version: string | null; source: string | null; update: string | null }
export type ModuleDetail = Module & {
  yaml: string; files: string[]; spec: ModuleSpec; templates: Record<string, string>; static_files: Record<string, string>
  input_use?: Record<string, InputUse>
  /** Files the editor cannot edit (binary, larger than 256 KiB, nested); saving keeps them. */
  kept_files: string[]
}
/** The last result of one service check on a machine. */
export type ServiceCheck = {
  module: string; source: string; name: string; type: 'http' | 'tcp' | 'service' | 'command'; target: string
  status: 'ok' | 'failed' | 'unknown'; reason: string; ms: number | null; checked: number | null; since: number | null
  /** the last 24 hours in 15-minute steps: [start, ok, failed, unknown, mean ms] */
  history?: [number, number, number, number, number | null][]
}
export type ServiceMachine = { name: string; checked: number | null; error: string | null; checks: ServiceCheck[]; waiting: string[] }
export type ServiceReport = { interval_min: number; machines: ServiceMachine[]; summary: Record<ServiceCheck['status'], number> }
export type ModuleCheck = {
  ok: boolean; parsed: boolean; errors: string[]; warnings: string[]; yaml: string
  spec: ModuleSpec  // an unparsable draft returns {} here: check `parsed` first
  module: Omit<Module, 'used_by' | 'in_baseline' | 'drift_on' | 'overrides' | 'hub'>
}
/** An account of a person on a machine (models.LoginUser). `users: null`: the area was never used there. */
export interface LoginUser { name: string; ssh_keys: string[]; sudo: boolean }
export type StepParam = { key: string; type: 'string' | 'text' | 'bool' | 'int' | 'list' | 'choice' | 'mode' | 'map'; help: string; required: boolean; default: unknown; options: string[] }
export type StepTypes = Record<string, { label: string; help: string; params: StepParam[] }>
export type Baseline = { enabled: boolean; modules: ModuleSelection[]; exclude: string[]; users?: LoginUser[] | null }

export type Network = {
  bridge?: string | null; vlan?: number | null; mode: 'dhcp' | 'static'; address?: string | null; gateway?: string | null
  /** fixed MAC; empty = keep the one Proxmox generated */
  mac?: string | null
  /** only on the way to the API: it gives the card an address of this subnet */
  subnet?: string | null
  /** Proxmox firewall flag on the card; null = leave it as it is */
  firewall?: boolean | null
}
export const MAX_NICS = 8
/** A network and the address ranges Proxer assigns from (subnets/<id>.yaml). */
export type Subnet = {
  id: string; name: string; description: string; cidr: string; gateway: string | null; bridge: string | null; vlan: number | null
  ranges: string[]; dhcp: string[]; reserved: { address: string; note: string }[]
}
/** gateway, reserved, machine and host (in the spec), proxmox (a guest that is not), node, seen (DHCP), service, answers (unknown) */
export type AddressUse = { kind: string; name: string; note: string }
export type SubnetAddress = { address: string; uses: AddressUse[]; in_range: boolean; in_dhcp: boolean; problem: string | null }
export type SubnetOut = Subnet & {
  netmask: string; usage: { size: number; used: number; free: number; next: string | null }
  scan: { at: number; found: string[] } | null; addresses: SubnetAddress[]
}
export type SubnetSuggestion = Pick<Subnet, 'cidr' | 'gateway' | 'bridge' | 'vlan'>
export type SubnetList = {
  subnets: SubnetOut[]; broken: Record<string, string>; outside: { machine: string; card: number; address: string }[]
  suggestions: SubnetSuggestion[]; proxmox: { ok: boolean; error: string | null }
}
export type NextAddress = { addresses: string[]; gateway: string | null; bridge: string | null; vlan: number | null; answered: string[] }
/** `instance`: which copy this is, when the module is on the machine more than once (key: `<id>@<instance>`). */
export type ModuleSelection = { id: string; instance?: string | null; inputs: Record<string, unknown> }
/** One partition of a data disk: its file system and where it is mounted (swap has no mount point). */
export type Partition = {
  mount?: string | null
  fs: 'ext4' | 'xfs' | 'swap'
  /** null = the rest of the disk (the last partition only) */
  size_gb?: number | null
  options: string
  label?: string | null
}
/** A further disk of a VM (scsi10 and up) and its partitions. It only grows. */
export type DataDisk = { size_gb: number; storage?: string | null; partitions: Partition[] }
/** What a new machine starts with: the size of the boot disk and the data disks. */
export type DiskLayout = { root_gb: number; disks: DataDisk[] }
/** A further volume of a container (mp<n>), known by its mount point; it only grows. */
export type Volume = { mount: string; size_gb: number; storage?: string | null; backup: boolean }
/** What only a container has. */
export type ContainerOptions = { swap_mb: number; nesting: boolean; volumes: Volume[] }
/** GET /api/container-templates: the system templates of Proxmox; `id` is what a container names as its image */
export type ContainerTemplate = { id: string; os: string; os_version: string; version: string; file: string; downloaded: boolean }
export type ContainerTemplates = { ok: boolean; error?: string; default: string; templates: ContainerTemplate[] }
export type VM = {
  name: string
  /** container = an LXC container, `image` is a system template then; fixed once the machine exists */
  type?: 'vm' | 'container'
  description: string
  node?: string | null
  vmid?: number | null
  image: string
  cores: number
  memory_mb: number
  disk: { size_gb: number; storage?: string | null }
  /** data disks; the module `disks` sets their partitions up on the guest */
  disks?: DataDisk[] | null
  /** only with type container */
  container?: ContainerOptions | null
  /** net0, net1, …: the first card carries the default gateway and is the one Proxer connects to. */
  networks: Network[]
  user: string
  /** the port Proxer connects to (see the ssh module) */
  ssh_port: number
  ssh_keys: string[]
  tags: string[]
  started: boolean
  on_boot: boolean
  modules: ModuleSelection[]
  guest_drift: boolean
  baseline?: boolean
  /** taken over from Proxmox, not built by Proxer: image unused, never replaced, hands off until tagged `proxer` */
  imported?: boolean
  /** a finished system that Proxer runs but does not configure; its image decides, by hand only for an imported VM */
  appliance?: boolean | null
  /** where its web interface is: http://{address}:8123, or a name of its own */
  web?: string | null
  /** the rule "backup before a replace" for this machine alone; left out = the setting */
  replace_backup?: 'off' | 'warn' | 'block' | null
  /** further DNS names next to the one a DNS connection builds from its pattern */
  dns_names?: string[]
  /** accounts of people, next to those of the baseline */
  users?: LoginUser[] | null
}
export type VMOut = {
  vm: VM; secrets_set: string[]; address: string | null; drift: number
  /** What runs on the VM in run order: baseline modules (unless excluded) and its own. */
  modules_effective: { id: string; source: 'baseline' | 'vm' | `app:${string}` }[]
  module_warnings: string[]
  /** Proxer's login user is settled: a save with another one is refused */
  login_fixed?: boolean
}

/** One target of modules, updates and job scopes: a VM or a physical host (names are unique across both). */
/** modules: the ids of what runs on it, baseline included. on_proxmox: it was created there. kernel: of a host, from its connection check */
export type MachineRef = { kind: 'vm' | 'host'; name: string; tags: string[]; address: string | null; modules?: string[]; on_proxmox?: boolean; kernel?: string }

// --- physical hosts (models.Host, hosts_api.py) ---
export type Host = {
  name: string; description: string
  /** IP address or DNS name Proxer connects to */
  address: string
  ssh_port: number; user: string; tags: string[]
  /** false: runs leave the host out */
  enabled: boolean
  modules: ModuleSelection[]; guest_drift: boolean
  /** off by default, unlike a VM: the machine existed before */
  baseline: boolean
  dns_names: string[]
  users?: LoginUser[] | null
}
export type HostFacts = {
  os_id: string; os_version: string; os_name: string; arch: string; kernel: string; hostname: string
  cpus: number; memory_mb: number; model: string; virt: string
}
/** Result of the last connection check with the saved address, port and user. connected: one has succeeded. */
export type HostConnection = {
  connected: boolean; checked: number | null; ok: boolean | null; error: string | null; last_ok: number | null
  facts: HostFacts | null; note: string | null; fingerprints: string[]
}
export type HostOut = {
  host: Host; connection: HostConnection; secrets_set: string[]; drift: number
  modules_effective: VMOut['modules_effective']; module_warnings: string[]; login_fixed?: boolean
}
export type HostSupport = { os: { id: string; label: string; versions: string[]; note: string }[]; arch: { id: string; label: string }[] }
export type HostList = { hosts: HostOut[]; broken: Record<string, string>; support: HostSupport }

/** GET /api/hosts/<name>/analysis: what the last requested analysis found. Never runs on its own. */
export type AnalysisContainer = { name: string; image: string; state: string }
export type AnalysisStack = {
  name: string; services: AnalysisContainer[]; folder: string; files: string[]; env_file: boolean
  importable: boolean; conflicts: string[]
  /** id of the module an import would create */
  module: string
  in_spec: boolean
}
export type HostAnalysis = {
  analyzed: number; by: string | null; error: string | null
  modules: { id: string; name: string; packages: string[]; in_spec: boolean }[]
  stacks: AnalysisStack[]; containers: AnalysisContainer[]
  ports: { port: number; proto: string; address: string; process: string }[]; services: string[]
}
export type HostImport = { modules: string[]; stacks: string[]; secrets: string[] }

export type VMStatus = {
  found: boolean; vmid: number | null; node: string | null; status: string | null; uptime: number
  cpu: number; cpus: number; mem: number; maxmem: number; maxdisk: number; netin: number; netout: number
  ipv4: string[]; lock: string | null
}
export type StatusReport = { configured: boolean; ok: boolean; error: string | null; checked: number; vms: Record<string, VMStatus> }

export type Template = { label: string; vmid: number; node?: string | null }
export type Settings = {
  acme_email?: string | null
  proxmox_endpoint: string
  proxmox_insecure: boolean
  proxmox_pool: string | null
  default_node: string
  default_storage: string
  default_bridge: string
  default_ssh_keys: string[]
  proxer_storage: string
  storage_mount: string
  template_vmid_min: number
  template_vmid_max: number
  drift_interval_min: number
  /** how often the service checks of the modules are asked; 0 = only in runs */
  service_check_interval_min: number
  connection_check_interval_min: number
  sizing_interval_min: number
  /** on how many machines a run that only reads works at once, 1 to 16; 1 = one after the other */
  parallel_machines: number
  /** How many runs go at once when they cannot meet; 1 = one at a time. */
  parallel_runs: number
  keep_runs: number
  keep_output_days: number
  /** before a replace: look for the VM's newest backup. warn = say it, block = no replace without a current one */
  replace_backup: 'off' | 'warn' | 'block'
  replace_backup_max_age_hours: number
  /** keep a backup job in Proxmox for every job that only backs up machines on a schedule */
  proxmox_backup_jobs: boolean
  /** update and vulnerability check of every running machine every N hours; 0 = off */
  updates_interval_hours: number
  /** look for a new release of Proxer every N hours; 0 = off */
  release_check_hours: number
  alerts: Alerts
  /** global notification channels; empty = nothing is sent */
  notifications: NotifyChannel[]
  summary?: DailySummary
  /** image of a machine that names none (an image id or a static template key); '' = none */
  default_image: string
  /** layout of a machine that names none: boot disk size and data disks */
  default_layout: DiskLayout
  public_url?: string | null
  /** null = PROXER_LOG_LEVEL from the environment (default info) */
  log_level?: LogLevel | null
  /** a private git repository that mirrors the workspace; url null = off */
  git_remote: GitRemote
  /** the second place for the backups of Proxer itself: an NFS share (server:/path, '' = none) and how many copies stay there (0 = all) */
  own_backup?: OwnBackupTarget
  /** the folder of a vault on a machine the documentation is written to (set on the page Documentation) */
  documentation?: NotesFolder
  /** the AI mode; switched with its own routes, a save of the settings leaves it alone */
  ai?: { enabled: boolean; machine: string | null }
  /** where modules and images are installed from (Settings > Hub) */
  hub?: HubSettings
  templates: Record<string, Template>
}
/** `sources`: index URLs, searched in this order. `refresh_hours`: how often the indexes are fetched again, 0 = never. */
export type HubSettings = { sources: string[]; refresh_hours: number }

/** proxer.yaml `git_remote`: SSH address (git@host:owner/repo.git or ssh://…) and the branch that receives the history */
export type GitRemote = { url?: string | null; branch: string }
export type GitRemoteErrorKind = 'rejected' | 'remote_rejected' | 'host_key' | 'read_only' | 'auth' | 'network' | 'timeout' | 'error'
/** GET /api/git-remote: the saved address, Proxer's public key for it and how far the remote is */
export type GitRemoteStatus = {
  configured: boolean
  url: string | null
  branch: string
  /** the host as it stands in known_hosts ([host]:port for another port than 22) */
  host: string | null
  public_key: string
  /** host keys stored at the first contact */
  host_keys: { host: string; type: string; fingerprint: string }[]
  head: string | null
  /** commits the remote does not have yet; null = no remote set */
  pending: number | null
  syncing: boolean
  last_sync: { at: number; commit: string; url: string; branch: string } | null
  last_error: { at: number; kind: GitRemoteErrorKind; message: string } | null
}
export type GitRemoteTest = { ok: boolean; kind: GitRemoteErrorKind | null; message: string; status: GitRemoteStatus }

/** From which severity on channels with the event `vulns` hear of vulnerabilities the last scan did not have */
export type Alerts = { min_severity: 'critical' | 'high' | 'medium' | 'low' }

/** id of an event a channel can subscribe to; the list comes from GET /api/notifications/events */
export type NotifyEvent = string
export type NotifyEventInfo = { id: NotifyEvent; label: string; hint: string; default: boolean }
export type ChannelTLS = { verify: boolean; ca?: string | null }
/** secret, topic_secret, token_secret: names of secret-store entries, never values */
export type NotifyChannel = { name: string; events: NotifyEvent[] } & (
  | { type: 'discord'; secret: string; mention?: string | null }
  | { type: 'telegram'; secret: string; chat_id: string }
  | { type: 'ntfy'; url: string; topic: string | null; topic_secret: string | null; secret: string | null; tls: ChannelTLS }
  | { type: 'smtp'; host: string; port: number; security: 'starttls' | 'tls' | 'none'; username: string | null; secret: string | null; sender: string; to: string[]; tls: ChannelTLS }
  | { type: 'webhook'; secret: string; token_secret: string | null; token_header: string; tls: ChannelTLS }
)
/** proxer.yaml `summary`: the message once a day, to the channels with the event `summary`. `time`: local time of the container */
export type DailySummary = { enabled: boolean; time: string; language: 'en' | 'de'; only_problems: boolean }
/** GET /api/summary: what it would say now. `machine` null: about none, or about several */
export type SummaryFact = { level: 'bad' | 'soon' | 'info'; kind: string; machine: string | null; text: string; href: string }
export type SummaryReport = {
  title: string; quiet: boolean; facts: SummaryFact[]; counts: Record<SummaryFact['level'], number>
  next: number | null; last: { at: number; channels: string[] } | null; channels: string[]
}
export type TelegramChat = { id: string; name: string; type: string }
/** last delivery since Proxer started */
export type ChannelStatus = { at: number; ok: boolean; error: string | null }

export type LogLevel = 'debug' | 'info' | 'warning' | 'error'
export interface LogLine { seq: number; t: number; level: LogLevel; logger: string; msg: string; trace?: string }
export interface Logs { level: LogLevel; levels: LogLevel[]; size: number; lines: LogLine[] }

export type AuditArea = 'run' | 'machine' | 'app' | 'module' | 'image' | 'job' | 'network' | 'connection' | 'secret' | 'backup' | 'settings' | 'account' | 'login'
export type AuditVia = 'ui' | 'chat' | 'api' | 'mcp' | 'cli' | 'hook' | 'schedule' | 'system'
/** One line of the audit log: `what` and `target` together are a sentence. `actor`: user:<name>, token:<name>, scheduler, hook, cli, unknown */
export interface AuditEntry {
  id: string; t: number; actor: string; via: AuditVia; area: AuditArea; what: string; target: string
  outcome: 'ok' | 'refused' | 'failed' | 'running' | 'cancelled' | 'waiting' | 'unknown'
  detail?: string; client?: string; run?: string; commits?: string[]
  /** all of them, when the target only says how many */
  names?: string[]
}
/** `actors`: everybody in the log, whatever the filter says */
export interface AuditPage { entries: AuditEntry[]; more: boolean; actors: string[] }

/** state: current (young enough), stale, missing (storages read, none found), unknown (not readable) */
export interface ReplaceBackup {
  state: 'current' | 'stale' | 'missing' | 'unknown'
  time: number | null; storage: string | null; volid: string | null; text: string
  /** the rule that holds for this machine: its own, else the setting */
  rule?: 'warn' | 'block'
}

// kind: create | update | resize | start | stop | replace | destroy | unmanaged | error (engine/vms.py)
export type Change = {
  vm: string; kind: string; machine?: 'vm' | 'container'; field: string | null; spec_field: string | null; current: unknown; desired: unknown
  note: string; destructive: boolean; vmid: number | null; status?: string
  /** replace and destroy: every disk of the VM as it is now; all of them go with it */
  loses?: string[] | null
  /** replace and destroy, unless the check is off: the newest backup of the VM on Proxmox's backup storages */
  backup?: ReplaceBackup | null
}
/** What of a plan does not fit on Proxmox (proxer/capacity.py). `unknown`: Proxmox does not say whether it does. It stops nothing. */
export type FitWarning = { vm: string; kind: 'memory' | 'disk' | 'cores' | 'address'; unknown: boolean; text: string; together?: string | null }
// GET /api/rollout (proxer/rollout.py): a deploy stage by stage
export type RolloutStage = 'spec' | 'proxmox' | 'guests' | 'verify'
export type RunRef = { id: string; action: string; target: string | null; finished: number; actor: string | null }
export type Commit = { hash: string; author: string; date: string; subject: string }
/** One file of a commit. `diff` is null for a binary file and when the limits of the answer are used up
 *  (`truncated`); credentials in it are masked by the server. */
export type CommitFile = {
  path: string; status: 'added' | 'modified' | 'deleted'; binary: boolean; added: number; deleted: number
  diff: string | null; truncated: boolean
}
/** GET /api/history/<hash>: `id` is the full hash, `hidden` counts files on protected paths (not shown),
 *  `runs` are the runs that started from this commit. */
export type CommitDetail = Commit & {
  id: string; files: CommitFile[]; hidden: number
  runs: { id: string; action: string; target: string | null; job_def: string | null; status: JobStatus; created: number }[]
}
/** GET /api/history/<hash>/restore?path=: what bringing a file back to its version of that commit would do.
 *  `problems` stop it, `warnings` do not; `diff` goes from the file of now to the one of then. */
export type RestorePreview = {
  commit: string; path: string; kind: 'machine' | 'host' | 'job' | 'baseline'; id: string
  change: 'create' | 'modify' | 'same'; diff: string; truncated: boolean; problems: string[]; warnings: string[]
}
/** POST /api/history/<hash>/restore: `changed` false when the file was like that already. */
export type RestoreResult = {
  ok: boolean; path: string; kind: RestorePreview['kind']; id: string; from: string
  changed: boolean; commit: string | null; pending: boolean; warnings: string[]
}
/** A change that is saved in the workspace but that git could not commit yet (GET /api/history/pending). */
export type PendingCommit = { message: string; author: string | null; paths: string[] }
export type RolloutGuest = {
  vm: string; vmid: number | null; kind?: 'vm' | 'container' | 'host'; exists: boolean; new: boolean; started: boolean; runs: boolean; reason: string
  modules: { id: string; name: string; source: string; steps: number; error: string | null }[]
  warnings: string[]; drift: number
}
export type Rollout = {
  target: string | null
  actions: Record<string, RolloutStage[]>
  spec: { head: Commit | null; since_last_rollout: Commit[]; last_rollout: RunRef | null; vms: number; broken: Record<string, string> }
  proxmox: { checked: number | null; summary: Record<string, number>; changes: Change[]; warnings?: FitWarning[]; error: string | null }
  guests: { vms: RolloutGuest[]; last_configure: RunRef | null }
  verify: { checked: number | null; ok: boolean | null; infra: number; guest: number; error?: string | null }
}
// POST /api/plan/preview: the Proxmox plan of one VM as edited (unsaved)
export type PlanPreview = { exists: boolean; vmid: number | null; changes: Change[]; replace: Change[]; unmanaged: boolean; warnings?: FitWarning[] }
// GET /api/import/vms, POST /api/import/vms/preview (engine/importer.py)
export type ImportCandidate = {
  vmid: number; name: string; node: string | null; type: 'qemu' | 'lxc'; status: string | null; tags: string[]
  tagged: boolean; cores: number | null; memory_mb: number; managed_by: string | null; importable: boolean; reason: string
}
/** A machine on Proxmox that is not in the workspace. `linkable`: it can be taken in, `reason` says why not. */
export type ForeignGuest = {
  vmid: number; name: string; node: string | null; type: 'qemu' | 'lxc'; status: string | null; tags: string[]; tagged: boolean; cores: number | null
  memory_mb: number; disk_gb: number; uptime: number; pool: string | null; suggested_name: string; linkable: boolean; reason: string
}
/** `sees_all`: Proxmox shows Proxer every machine, or only its pool; `command` gives it the right. */
export type ForeignGuests = { ok: boolean; error: string | null; sees_all: boolean | null; command: string; guests: ForeignGuest[] }
export type ImportEntry = {
  vmid: number; proxmox_name: string; node: string | null; name: string; suggested_name: string; vm: VM | null
  tagged: boolean; unmapped: string[]; conflicts: string[]
}
export type DriftItem = Partial<Change> & { level: 'infra' | 'guest'; vm: string; kind: string; module?: string; step?: string; note?: string }
export type Drift = { checked: number | null; ok: boolean; error?: string | null; items: DriftItem[] }

export type ImageVersion = { vmid: number; name: string; node: string }
export type ImageFile = { path: string; content: string; mode: string; owner: string }
export type ImageVMDefaults = { cores?: number | null; memory_mb?: number | null; disk_gb?: number | null; modules: string[] }
export type Image = {
  id: string; name: string; description?: string; url: string; checksum_url?: string | null; checksum?: string | null
  os: 'ubuntu' | 'debian' | 'other'; packages: string[]; upgrade: boolean; schedule?: string | null
  build_disk_gb?: number
  node?: string | null; storage?: string | null
  // build VM (models.Image)
  cores?: number; memory_mb?: number; cpu?: string; machine?: 'q35' | 'pc'; bios?: 'seabios' | 'ovmf'
  // customising the template
  timezone?: string | null; locale?: string | null; remove_packages?: string[]; files?: ImageFile[]; commands?: string[]
  cloud_config?: Record<string, unknown>; tags?: string[]; vm_defaults?: ImageVMDefaults
  /** a finished system: its disk becomes the template as it is, and its machines are not configured */
  appliance?: boolean
  /** where its machines have their web interface: http://{address}:8123 */
  web?: string | null
}
/** `hub`: where the image comes from and whether the hub has a newer definition, as for modules. */
export type ImageOut = Image & { versions: ImageVersion[]; hub?: ModuleHub }

// The hub (docs/hub.md): the catalog of modules, images and sets, and what of it is in the workspace
export type HubInstalled = { version: string; state: HubState }
/** One index: `bundled` = the snapshot inside Proxer stands in, `fetched_at` in Unix seconds. */
export type HubSource = { url: string; name: string; ok: boolean; error: string; fetched_at: number | null; bundled: boolean }
export type HubModule = {
  id: string; name: string; description: string; category: string; icon: string; homepage: string
  os: string[]; requires: string[]; conflicts: string[]
  /** `latest`, `min_proxer`, `compatible`: the newest version this Proxer can run; false = there is none */
  latest: string; versions: string[]; min_proxer: string; compatible: boolean; source: string
  installed: HubInstalled | null
  /** the version an update would install */
  update: string | null
} & Helper
export type HubImage = {
  id: string; name: string; description: string; os: string; version: string; min_proxer: string; compatible: boolean
  source: string; image: Image; installed: HubInstalled | null; update: string | null
}
/** A named bundle; `missing` = its modules and images that are not in the workspace. */
export type HubSet = { id: string; name: string; description: string; modules: string[]; images: string[]; missing: string[] }
/** An app set of the hub (docs/app-sets.md); every version is installed next to the others. */
export type HubAppSet = {
  id: string; name: string; description: string; category: string; icon: string; homepage: string; min_proxer: string
  modules: string[]; images: string[]; latest: string; versions: string[]; compatible: boolean; source: string
  installed: HubInstalled[]; update: string | null
}
/** GET /api/hub/app-sets/{id}: `services` are the containers with the default answers, `texts` the files. */
export type HubAppSetPreview = {
  id: string; version: string; source: string; installed: HubInstalled | null; compared_with: string | null
  set: { name: string; description: string; notes: string; ask: Record<string, { label: string; help: string; type: string }>
    needs: { database: { engine: string[]; options: string[] } | null } }
  texts: Record<string, string>; files: HubFile[]
  services: { module: string; service: string; image: string; ports: string[]; risks: string[] }[]
  modules: { id: string; installed: boolean; in_hub: boolean; optional?: boolean }[]
}
export type HubCatalog = { sources: HubSource[]; modules: HubModule[]; images: HubImage[]; sets: HubSet[]; app_sets?: HubAppSet[]; updates: number }
export type HubUpdate = { id: string; name: string; installed: string; latest: string; state: HubState }
export type HubUpdates = { checked_at: number | null; modules: HubUpdate[]; images: HubUpdate[]; app_sets?: HubUpdate[] }
export type HubFile = { path: string; status: 'added' | 'changed' | 'removed' | 'same'; diff: string }
/** GET /api/hub/modules/{id}: one version before it is installed, against the module in the workspace. */
export type HubPreview = {
  id: string; version: string; source: string
  module: Omit<Module, 'used_by' | 'in_baseline' | 'drift_on' | 'overrides' | 'hub' | 'source' | 'errors'>
  /** every shell line of the module's command steps, as written */
  commands: string[]; files: HubFile[]; requires_missing: string[]; installed: HubInstalled | null
}
/** GET /api/hub/images/{id}: `diff` is a unified diff of the YAML, empty when the image is not in the workspace. */
export type HubImageDetail = { id: string; version: string; image: Image; installed: HubInstalled | null; update: string | null; diff: string }
/** `images` and `baseline` come with a set: the images it added and the modules it newly put into the baseline. */
export type HubInstallResult = { installed: { id: string; version: string }[]; images?: string[]; baseline?: string[]; commit: string }
/** `default`: whether the added image is the default image now. */
export type HubImageAdded = { id: string; version: string; default: boolean; commit: string }
/** `installed`: requirements the new version of a module brought. */
export type HubUpdateResult = { id: string; version: string; state: HubState; installed?: { id: string; version: string }[]; commit: string }

export type ScheduleAction = 'image-build' | 'drift' | 'configure' | 'apply' | 'backup' | 'updates' | 'upgrade' | 'certificate'
/** A cron trigger (GET /api/schedules): of a job definition (action 'pipeline'), an image or the drift check. */
/** One check that repeats (GET /api/checks). */
export type CheckRow = {
  id: string; title: string; text: string; href: string; on: boolean; automatic: boolean
  setting: { key: string; value: number; unit: 'minutes' | 'hours'; max: number } | null  // in the settings; 0 = off
  jobs: { id: string; name: string; enabled: boolean; schedules: string[]; also: string[] }[]
  actions: string[]  // a job with one of these steps does the check
  next: number | null; last: { at: number | null; run: string | null; status: string | null } | null
  result: { state: 'ok' | 'warn' | 'bad'; text: string } | null; events: string[]; channels: string[]
}
export type ScheduleRow = {
  id: string; cron: string; action: ScheduleAction | 'pipeline'; target?: string | null; enabled: boolean
  options?: Record<string, unknown>; job_def: string | null; name: string
  next: number | null; error: string | null; builtin: boolean
  last: { due?: number; status?: string; job?: string; at?: number; error?: string } | null
}

// Update status per VM (engine/updates.py, GET /api/updates)
export type AptPackage = { name: string; current: string | null; candidate: string; origin: string; security: boolean }
export type ContainerStatus = 'current' | 'outdated' | 'recreate' | 'pinned' | 'local' | 'unknown'
export type UpdateContainer = {
  name: string; image: string; image_id: string; project: string | null; service: string | null; state: string
  status: ContainerStatus; note: string
  newer?: { tag: string; major: boolean }[]; version_note?: string  // higher versions than its fixed tag; why nobody knows
}
/** POST /api/image-updates (and /preview): where a newer version is written, and the run that brings it to the machine. */
export type ImageUpdate = {
  saved: boolean; backup: boolean; back_up: string[]
  place: { kind: 'app' | 'machine' | 'job'; id: string; module: string; changes: { image: string; from: string; to: string }[]; also: string[] }
  run: { action: 'app-install' | 'configure'; target: string } | { job: string }
}
export type UpdateStack = { name: string; status: string; working_dir: string | null; config_files: string[]; containers: string[]; outdated: number }
export type UpdateSummary = { packages: number; security: number; reboot: boolean; images_outdated: number; images_unknown: number; images_newer?: number }
export type UpdateReport = {
  vm: string; checked: number | null; host?: string | null; ok?: boolean; error?: string | null; os?: string
  apt_supported?: boolean; apt_error?: string | null; packages?: AptPackage[]; held?: string[]
  reboot_required?: boolean; reboot_packages?: string[]
  docker?: boolean; docker_error?: string | null; stacks?: UpdateStack[]; containers?: UpdateContainer[]
  summary?: UpdateSummary
  skipped?: string; skipped_at?: number  // the last check could not reach this VM
}

// GET /api/vulns (engine/vulns.py)
export type VulnSeverity = 'critical' | 'high' | 'medium' | 'low' | 'negligible' | 'unknown'
export type VulnFix = 'fixable' | 'pending' | 'none' | 'image-update' | 'rebuild' | 'reboot'
export type VulnFinding = {
  id: string; cve: string | null; severity: VulnSeverity; score: number | null; summary: string
  package: string; binaries: string[]; version: string; fixed: string | null; candidate: string | null
  fix: VulnFix; target: 'host' | 'image'; image?: string; modules?: string[]; published?: string
  /** kernel findings: the running kernel's release; upgrade = the meta packages that bring the fixed kernel */
  kernel?: string; upgrade?: string[]
}
export type VulnSummary = Record<VulnSeverity, number> & { total: number; fixable: number; kernel?: number }
/** The kernel of a guest: only the running one is judged; a fix comes as a new kernel through the meta package.
 * assessed false: it is no package of the distribution, so no findings means "not known" (missing in older reports) */
export type VulnKernel = { running: string; version: string | null; installed: string[]; newest: string | null; candidate: string | null; meta: string[]; reboot: boolean; assessed?: boolean }
export type VulnImage = {
  image: string; image_id: string; containers: string[]; stacks: string[]; os: string; ecosystem: string | null
  packages_scanned: number; status: string; error: string | null; summary?: VulnSummary
}
export type VulnReport = {
  /** error: the last scan failed; findings are then the ones of the last good scan (error_at = when it failed) */
  vm: string; checked: number; error: string | null; error_at?: number | null; os: string; ecosystem: string | null; packages_scanned: number
  findings: VulnFinding[]; images: VulnImage[]; summary?: VulnSummary; kernel?: VulnKernel | null
  /** keys of the findings the scan before did not have */
  new?: string[]
}

export type TokenScope = 'read' | 'write' | 'admin' | 'secrets'
export type ApiToken = {
  name: string; created: number; last_used: number | null; scope: TokenScope; expires: number | null
  /** what it deletes waits for a person (GET /api/deletions) */
  approve_deletes: boolean
  envs: { env: string; name: string; level: EnvLevel }[]
}
export type Connection = { pinned_endpoint: string | null; tls: 'ca' | 'system' | 'off'; ca_file: string | null }
/** A storage of the default node, as Proxmox reports it. */
export type ProxmoxStorage = { storage: string; content?: string; node?: string; status?: string; plugintype?: string; shared?: number; disk?: number; maxdisk?: number }
/** GET /api/space: what the last space check found. `low`: over the limit of that check. */
export type SpaceDisk = { name: string; type: string; size: number; used: number; free: number; percent: number; limit: number; low: boolean }
export type SpaceFound = { checked: number; read: number | null; error: string | null; disks: SpaceDisk[] }
export type SpaceReport = {
  machines: ({ name: string } & SpaceFound)[]; storages: SpaceFound | null
  jobs: { id: string; name: string; enabled: boolean; schedules: string[] }[]
}
/** Where an entry of the page "What runs where" is written down. Without an id: not for this account. */
export type RunsBy = { kind: 'job' | 'app' | 'connection' | 'machine' | 'baseline'; id: string; name: string }
export type RunsRecord = { name: string; type: string; value: string; connection?: string; by: RunsBy }
export type RunsProxy = { domains: string[]; target: string; connection?: string; by: RunsBy }
export type RunsFolder = { path: string; kind: 'nfs' | 'smb' | 'folder' | 'volume'; share?: string; readonly?: boolean; open_to: string[]; connection?: string; by: RunsBy }
export type RunsJob = { id: string; name: string; actions: string[]; enabled: boolean; schedules: string[] }
export type RunsMachine = {
  name: string; kind: 'vm' | 'container' | 'host'; address: string | null; started: boolean; tags: string[]
  apps: { id: string; name: string; set: string; part: 'app' | 'database' }[]; modules: { id: string; name: string; by: RunsBy }[]
  dns: RunsRecord[]; proxy: RunsProxy[]; nas: RunsFolder[]; jobs: RunsJob[]
}
export type WhatRuns = {
  machines: RunsMachine[]; elsewhere: { dns: RunsRecord[]; proxy: RunsProxy[]; nas: RunsFolder[] }
  unread: { id: string; name: string; error: string }[]
}
/** One page of the documentation (GET /api/documentation?text=true); `text` is Markdown for Obsidian. */
export type DocPage = { path: string; kind: 'overview' | 'machine' | 'host' | 'app' | 'service' | 'network' | 'job'; id: string; title: string; text: string }
/** A page that is not given out. `leak`: a text on it holds a value of the secret store, `secrets`: of these entries, as far as this account may list them. */
export type DocHeld = { path: string; kind: DocPage['kind']; id: string; leak: boolean; secrets: string[] }
export type Documentation = { folder: string; own_folder: string; pages: DocPage[]; held: DocHeld[]; unread: string[] }
/** proxer.yaml `documentation`: the vault the pages are written to, in `Homelab/` in it: a folder on a machine, or a git repository (`url`; `path` is then a folder in it, or empty) */
export type NotesPlace = { machine: string | null; path: string; url: string | null; branch: string }
export type NotesFolder = NotesPlace & { enabled: boolean }
/** GET /api/documentation/folder. `waiting`: pages that are left alone until somebody decides, `mine`: pages the user keeps,
 * `left`: older versions of held pages, `machines`: those that can be chosen (admins only) */
export type NotesFolderStatus = NotesFolder & {
  writing: boolean; pending: boolean; next: number | null
  last: { at: number; ok: boolean; kind: string | null; message: string; written: number | null; archived: number | null } | null
  waiting: { path: string; why: 'changed' | 'there' | 'deleted' | 'gone'; since: number }[]
  mine: string[]; left: string[]
  machines: { name: string; kind: 'vm' | 'container' | 'host' }[]
  public_key: string | null; host_keys: GitRemoteStatus['host_keys']  // for the repository, admins only
}
export type NotesFolderTest = { ok: boolean; message: string; owner?: string | null; obsidian?: boolean; empty?: boolean; homelab?: boolean }
/** GET /api/map: what is deployed, what depends on what, and how each part is. */
export type MapPart = {
  id: string; kind: 'node' | 'machine' | 'app' | 'database' | 'service'; name: string
  /** of a machine: vm, container or host; of a service: its provider */
  type?: string; address?: string | null; node?: string | null
  /** of an app or a database: where it runs; null when Proxer does not have that machine */
  machine?: string | null; set?: string; category?: string; icon?: string; engine?: string; container?: string
  label?: string; capabilities?: string[]; role?: 'proxy' | 'dns' | 'nas' | 'backup' | 'other'
}
export type MapLink = { from: string; to: string; kind: 'runs-on' | 'database' | 'proxy' | 'dns' | 'nas' | 'backup'; reason: string }
export type MapState = {
  state: 'ok' | 'busy' | 'warn' | 'bad' | 'off' | 'none'; text: string
  since?: number; checked?: number; ms?: number; uptime?: number; run?: string; detail?: string
}
export type MapReport = {
  checked: number; proxmox: { ok: boolean; error: string | null }; parts: MapPart[]; connections: MapLink[]; states: Record<string, MapState>
  unread: { kind: 'service' | 'machine' | 'app' | 'job' | 'baseline'; id: string; name: string; error: string }[]
}
/** The dashboard of the services (GET /api/dashboard). `own`: what Proxer says of a tile, without the changes in dashboard.yaml. */
export const DASHBOARD_COLORS = ['blue', 'teal', 'amber', 'purple', 'green', 'red', 'gray', 'pink', 'coral']
export const DASHBOARD_THEMES = ['proxer', 'aurora', 'blocks', 'rack', 'blueprint', 'terminal', 'eink'] as const
export type DashboardTheme = (typeof DASHBOARD_THEMES)[number]
type TileFields = { name: string; url: string; description: string; icon: string; color: string; group: string }
/** The logo for a light and for a dark ground. `plate`: the grounds it cannot be seen on by itself; `hue`: the colour of a tile
 *  that goes with it, empty when it has none. */
export type TileLogo = { light: string; dark: string; hue: string; plate: ('light' | 'dark')[] }
export type DashboardTile = TileFields & {
  id: string; kind: 'app' | 'service' | 'deployed' | 'host' | 'proxmox' | 'link'; hidden: boolean; own: TileFields
  /** hidden as long as nobody lists it: it has no web page, or is switched off */
  own_hidden: boolean
  /** not behind the lasting link */
  signed_in_only: boolean
  /** null: Proxer does not watch it */
  state: MapState | null
  /** null: none found (yet), then it has the icon of its kind */
  logo: TileLogo | null
  set?: string; category?: string; set_icon?: string; capabilities?: string[]
  /** of an app of another system, or of that system; not behind the lasting link */
  version?: string
}
export const WIDGET_KINDS = ['clock', 'note', 'attention', 'runs', 'drift', 'changes', 'updates', 'backups', 'certificates', 'services', 'machines', 'nodes', 'space', 'checks', 'energy'] as const
export type WidgetKind = (typeof WIDGET_KINDS)[number]
export type DashboardWidget = { id: string; kind: WidgetKind; title: string; text: string; signed_in_only: boolean }
export type WidgetItem = {
  state: MapState['state']; text?: string; sub?: string | null; href?: string; count?: number; percent?: number | null; days?: number | null; at?: number | null
  /** a run, named by runTitle() */
  run?: { action: string; target: string | null; job_def: string | null; options: Record<string, unknown> }
}
/** What a widget about Proxer says. Behind the lasting link without `text`, `href` and `items`. */
export type WidgetData = {
  state: MapState['state']; label: string; value?: number; of?: number; unit?: string; checked?: number
  bars?: { label: string; percent: number }[]; history?: [number, number, number, number][]
  text?: string; href?: string; items?: WidgetItem[]
}
/** Where something stands on the board: columns and rows, from 0. `id`: of a tile or a widget, or `group:<name>` for a heading. */
export type Place = { id: string; x: number; y: number; w: number; h: number }
type DashboardLook = { title: string; theme: DashboardTheme; accent: string; groups: string[]; layout: Place[] }
/** dashboard.yaml; of a tile only what differs. */
export type DashboardConfig = DashboardLook & { logos: boolean; widgets: DashboardWidget[]; tiles: ({ id: string; hidden: boolean; signed_in_only: boolean } & Partial<TileFields>)[] }
type Shown = { checked: number; data: Partial<Record<WidgetKind, WidgetData>> }
/** The dashboard as its lasting link shows it (GET /api/kiosk): only what is not hidden. `instance` is another one after a restart. */
export type SharedDashboard = DashboardLook & Shown & { instance: string; widgets: Omit<DashboardWidget, 'signed_in_only'>[]; tiles: Omit<DashboardTile, 'own' | 'own_hidden' | 'hidden' | 'signed_in_only'>[] }
/** The lasting link itself; `key` only in the answer that made it. */
export type DashboardLink = { active: boolean; created: number | null; by: string | null; key?: string }
export type DashboardReport = DashboardLook & Shown & { logos: boolean; error: string | null; tiles: DashboardTile[]; widgets: DashboardWidget[]; config: DashboardConfig | null }
/** What a function of Proxer needs (GET /api/needs). `missing`: in use and cannot work; `unused`: not set up, nothing waits for it. */
export type Need = { text: string; state: 'ok' | 'missing' | 'unknown'; required: boolean; detail: string; href: string; action: string }
export type Feature = {
  id: string; title: string; area: string; text: string; href: string; state: 'ready' | 'partly' | 'missing' | 'unused' | 'unknown'; used: boolean
  needs: Need[]; without: string; notes: string[]; doc: string
}
export type NeedsReport = { features: Feature[] }
export type NodesInfo = { ok: boolean; error?: string; nodes?: Record<string, unknown>[]; storages?: ProxmoxStorage[]; bridges?: string[] }

export type JobAction = 'plan' | 'apply' | 'configure' | 'check' | 'deploy' | 'destroy' | 'drift' | 'image-build' | 'power'
  | 'updates' | 'upgrade' | 'dns-check' | 'dns-apply' | 'proxy-check' | 'proxy-apply' | 'nas-check' | 'nas-apply'
  | 'pbs-check' | 'pbs-apply' | 'vm-backup' | 'vm-restore' | 'restore-test' | 'certificate' | 'service-check' | 'space-check' | 'module-remove'
  | 'app-install' | 'app-remove' | 'vm-rename' | 'service-user'
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
export type Job = {
  id: string; action: JobAction | 'pipeline'; target: string | null; options: Record<string, unknown>; source: string
  status: JobStatus; created: number; finished: number | null; lines: number
  job_def: string | null; actor: string | null; params: Record<string, unknown>; rerun_of: string | null
  started: number | null; cancel_requested: boolean; stages: { name: string; status: string }[]
  /** "End now" was asked for: the step in work is ended as well. */
  end_now?: boolean
  /** How it ended: it worked, with notes, found nothing to do, was cancelled or failed. null while it goes. */
  outcome?: 'succeeded' | 'notes' | 'nothing' | 'cancelled' | 'failed' | null
  /** The workspace commit (full hash) the run started from; runs of older versions have none. */
  commit?: string | null
  /** The machines it works on; null: not (only) about machines it names. */
  machines?: string[] | null
  /** In the queue, not started yet: at `position` (1 = first), and waits for the run `waits_for`, `waits_why` says why (both null when this account may not see that one; only `waits_for` null: it waits for a free slot). */
  waiting?: boolean
  /** It ended while it waited: taken back, or Proxer stopped. */
  never_started?: boolean
  position?: number | null
  waits_for?: { id: string; action: JobAction | 'pipeline'; target: string | null } | null
  waits_why?: string | null
}
export type JobEvent = { type: string; kind?: string; t: number; [k: string]: unknown }
export type PipelineStepState = {
  name: string; action: JobDefAction; hosts: string[]; skipped_hosts: string[]; modules: string[] | null
  continue_on_error: boolean; status: string; host_status: Record<string, string>
  started?: number; finished?: number; allowed_failure?: boolean
}
export type PipelineState = { name: string; stages: { name: string; status: string; steps: PipelineStepState[] }[] }
/** what one step of a run did in full; `running`: what it has printed so far */
export type StepOutput = { n: number; command: string; output: string; exit: number | null; cut: boolean; seconds: number; running: boolean }
export type JobFull = Job & { log: string[]; log_times?: (number | null)[]; events: JobEvent[]; pipeline: PipelineState | null }

// Job definitions (jobs/<id>.yaml)
export type JobDefAction = 'configure' | 'check' | 'apply' | 'deploy' | 'plan' | 'drift' | 'updates' | 'upgrade'
  | 'image-build' | 'power' | 'backup' | 'dns-check' | 'dns-apply' | 'dns-record' | 'dns-machines'
  | 'proxy-check' | 'proxy-apply' | 'proxy-host' | 'nas-check' | 'nas-apply'
  | 'nas-share' | 'pbs-check' | 'pbs-apply' | 'vm-backup' | 'restore-test' | 'certificate' | 'service-check' | 'space-check' | 'command' | 'http' | 'wait'
export type HostScope = { all: boolean; names: string[]; tags: string[]; exclude: string[] }
export type PipelineStep = {
  name: string; action: JobDefAction; hosts: HostScope; modules: ModuleSelection[] | null
  target?: string | null; options: Record<string, unknown>; continue_on_error: boolean
}
export type Stage = { name: string; steps: PipelineStep[] }
export type NotifyOn = 'failure' | 'success' | 'always'
/** the end of a run on a global channel (Settings.notifications), by its name */
export type ChannelNotify = { channel: string; on: NotifyOn[] }
export type JobParam = { description: string; default: string | number | boolean | null }
export type JobDef = {
  id: string; name: string; description: string; enabled: boolean; stages: Stage[]
  triggers: { schedules: string[]; api: boolean }; notify: { channels: ChannelNotify[] }
  params: Record<string, JobParam>
}
export type JobDefOut = {
  job: JobDef; runs: Job[]; next: number | null; token: { created: number; last_used: number | null } | null
  secrets_set: string[]; running: boolean; waiting?: boolean; schedules?: { cron: string; error: string | null; next: number[] }[]
}
export type HostPreview = { hosts: string[]; unknown: string[]; not_started: string[]; not_connected: string[] }
export type Info = {
  version: string; workspace: string; engine?: string; secrets_file: string
  secrets_present: boolean  // secrets.env exists
  token_present?: boolean  // and holds a Proxmox API token
  ssh_public_key: string | null
}
export type Check = { id: string; label: string; ok: boolean; detail: string; hint: string; warn_only: boolean }

/** What a token wants to delete (GET /api/deletions). `changed`: it would have deleted something else by the time it was approved. */
export type Deletion = {
  id: string; status: 'waiting' | 'running' | 'done' | 'failed' | 'rejected' | 'expired' | 'changed'
  title: string; lines: string[]; notes: string[]; request: string; token: string; created: number; expires: number
  decided: number | null; decided_by: string | null; run: string | null; error: string | null; can_decide: boolean
}

export type AuthStatus = { auth_enabled: boolean; configured: boolean; logged_in: boolean; min_password: number; max_password: number
  /** the login provider's name, null without one; the user of this session */
  sso?: string | null; user?: string | null }
export type UserRole = 'admin' | 'operator' | 'viewer'
/** GET /api/auth/me: a logged-in user or an API token */
/** What a machine group allows on its machines: see them, change and run them, destroy them. */
export type MachineRight = 'read' | 'run' | 'delete'
export type MachineGroup = { id: string; name: string; machines: string[]; access: { subject: string; rights: MachineRight[] }[] }
/** GET /api/machine-groups: the groups, and who (user:x, token:x) reaches only the machines of their groups. */
export type MachineAccess = { limited: string[]; groups: MachineGroup[] }
export type Me = {
  /** The machines this account is limited to, with its rights; null: every machine. */
  machines?: Record<string, MachineRight[]> | null
  kind: 'user' | 'token'; name: string; role: UserRole | null; scope: string; admin: boolean
  display_name?: string; owner?: boolean; sso?: boolean
}
/** The login provider (GET /api/oidc); the client secret never comes back. */
export type OidcConfig = {
  enabled: boolean; name: string; issuer: string; client_id: string; public_url: string; scopes: string[]
  groups_claim: string; roles: Partial<Record<UserRole, string[]>>; session_hours: number; ca: string | null
}
export type OidcStatus = { config: OidcConfig | null; secret_set: boolean; redirect_uri?: string }
export type User = {
  name: string; role: UserRole; display_name: string; disabled: boolean; owner: boolean
  created: number | null; last_login: number | null; sso?: boolean
}

export const emptyVM = (): VM => ({
  name: '', description: '', image: '', cores: 2, memory_mb: 2048,
  disk: { size_gb: 32 }, disks: [], networks: [{ mode: 'dhcp' }], user: 'proxer', ssh_port: 22, ssh_keys: [], tags: [],
  started: true, on_boot: true, guest_drift: false, baseline: true, imported: false, modules: [],
})

/** A new machine or app somebody began to fill in: what the form held, without passwords (`left_out` names them). */
export type Draft = { id: string; kind: 'machine' | 'app'; data: Record<string, unknown>; left_out: string[]; by: string; created: number; updated: number }

/** The draft of a copy (GET /api/vms/{name}/copy): a card with `subnet` still has to get its address there. */
export type VMDraft = Omit<VM, 'networks'> & { networks: Network[] }
/** `files`: what changed; `mentions`: where a free text still has the old name, as "file: field". */
export type RenameResult = { files: string[]; mentions: string[]; run: Job | null }

export const emptyHost = (): Host => ({
  name: '', description: '', address: '', ssh_port: 22, user: 'proxer', tags: [], enabled: true,
  modules: [], guest_drift: false, baseline: false, dns_names: [],
})

// --- secret store (vault) ---
export type SecretKind = 'password' | 'token' | 'certificate' | 'ssh-key' | 'text' | 'url'
export type SecretInfo = {
  subject?: string; issuer?: string; not_before?: number; not_after?: number; serial?: string; dns_names?: string[]
  public_key?: string
}
/** Metadata of a vault entry; never the value. created_by: user | token:<name> | job:<id> | migration */
export type EnvLevel = 'none' | 'list' | 'read' | 'write'
export type EnvGrant = { subject: string; level: Exclude<EnvLevel, 'none'> }
/** A secret environment (vault.py): a group of secrets with its own access rules */
export type SecretEnv = {
  id: string; name: string; description: string; color: string; jobs: boolean; system: boolean
  access?: EnvGrant[]  // admins only
  count: number; level: EnvLevel; created?: number; updated?: number
}
export type EnvIn = { id?: string; name: string; description: string; color: string; jobs: boolean; access: EnvGrant[] }
export type EnvSubjects = {
  users: { name: string; role: UserRole; display_name: string }[]; roles: UserRole[]
  tokens: { name: string; scope: TokenScope }[]
}
export type SecretUse = { kind: 'vm' | 'host' | 'baseline' | 'job' | 'app' | 'module' | 'integration' | 'settings'; id: string; generate: boolean }
export type UsageKind = 'machine' | 'module' | 'job'
export type UsageRef = {
  kind: 'vm' | 'host' | 'baseline' | 'module' | 'job' | 'app' | 'image' | 'certificate' | 'integration' | 'secret' | 'documentation' | 'energy'
  id: string; how: string[]; missing: boolean
}
export type Usage = { used_by: UsageRef[]; uses: UsageRef[] }

// --- energy (energy.py, energy_api.py) ---
export type EnergyMeasured = { kind: 'node' | 'connection' | 'machine' | 'other'; id: string }
/** A smart plug and the device behind it: energy.yaml */
export type EnergyMeterSpec = { id: string; name: string; connection: string; power: string | null; energy: string | null; measures: EnergyMeasured }
export type EnergyConfig = { price: number | null; currency: string; meters: EnergyMeterSpec[] }
/** `null` = not known, never zero. `missing`: hours without a value */
export type EnergySum = { kwh: number | null; cost: number | null; missing: number }
export type EnergyPeriod = 'today' | 'month' | 'year'
export type EnergyMeter = {
  id: string; name: string; connection: string; measures: EnergyMeasured & { gone: boolean }
  watts: number | null; at: number | null; problem: string | null
  /** there is no energy counter: the kWh are the hourly means of the power */
  calculated: boolean; history_problem: string | null; until: number | null
} & Record<EnergyPeriod, EnergySum & { since: number | null }>
export type EnergyReport = {
  price: number | null; currency: string; error: string | null; checked: number; meters: EnergyMeter[]
  total: { watts: number | null; measured: number } & Record<EnergyPeriod, EnergySum & { measured: number; calculated: boolean }>
  connections: { id: string; name: string; error: string | null; history_error: string | null }[]
}
export type EnergySpan = 'hour' | 'day' | 'month'
export type EnergyBar = { key: string; kwh: Record<string, number | null>; running: boolean }
export type EnergyHistory = { error: string | null; period: EnergySpan; bars: EnergyBar[]; connections: { id: string; name: string; error: string | null }[] }
export type EnergySensor = { entity: string; name: string; kind: 'power' | 'energy'; unit: string; value: number | null; history: boolean }

export type SecretMeta = {
  name: string; kind: SecretKind; description: string; tags: string[]; fields: string[]; env: string
  created: number; updated: number; created_by: string; updated_by: string; version: number; info: SecretInfo
  access?: EnvLevel; used_by?: SecretUse[]
  /** only with two vaults in 1Password: agents may read it */
  shared?: boolean
}
export type SecretValue = { name: string; kind: SecretKind; value: string; fields: Record<string, string>; version: number }
export type SecretIn = {
  name?: string; kind: SecretKind; value?: string | null; fields?: Record<string, string> | null
  description?: string | null; tags?: string[] | null; generate?: boolean; length?: number; charset?: string
  env?: string | null; shared?: boolean | null
}
export type OnePasswordVault = { id: string; title: string; items?: number }
/** GET /api/onepassword (onepassword.py). sharing: what agents may read, by deployment (a machine, _app.<id>, ...) and environment */
export type OnePasswordStatus = {
  on: boolean; entries: number; sharing: { owners: Record<string, boolean>; envs: Record<string, boolean> }
  mode?: 'one' | 'two'; vault?: OnePasswordVault; shared?: OnePasswordVault | null; since?: number; by?: string
  pending?: number; waiting_deletes?: number; syncing?: boolean; last_sync?: number | null
  last_error?: { at: number; kind: string; message: string } | null
  missing?: string[]; failed?: { name: string; why: string }[]
  /** old: items that still have the name as their title; waiting: being changed */
  /** items that are not used any more and that 1Password does not let go */
  leftover?: { title: string; vault: string; why: string }[]
  tidy?: { old: number; waiting: number; failed: { name: string; why: string }[] }
  ignored?: { title: string; vault: string; why: string }[]
}
/** GET /api/onepassword/tidy: what an item looks like in 1Password, now and then. new_item: a new one takes its place */
export type OnePasswordLook = {
  name: string; title: string; new_title: string; type: string; new_type: string
  fields: { label: string; value: string }[]; new_item: boolean; note: string
}
/** One use of a secret by a module (grants.py). place: a machine, _baseline or _job.<id>; secret '*': the module computes the name */
export type SecretApproval = {
  place: string; module: string; secret: string; version: string
  state: 'approved' | 'missing' | 'changed' | 'revoked'
  by: string | null; at: number | null; host: boolean; can_approve: boolean
}
export type SecretAudit = { t: number; action: string; name: string; actor: string; kind?: string; value?: string }

// GET /api/variables (proxer/variables.py): every variable, read-only; secrets only as set/unset
export type VarSource = 'default' | 'baseline' | 'machine' | 'app' | 'unset'
export type VarInput = {
  key: string; label: string; type: InputType; required: boolean; help: string; expr: string; secret: boolean
  value: unknown; default: unknown; source: VarSource; templated: boolean; missing: boolean
  differs?: boolean; set?: boolean; stored?: string; secret_key?: string; vault_entry?: string
}
export type VarModule = {
  module: string; name: string; category: string; icon: string; exists: boolean
  inputs: VarInput[]; errors: string[]; vault_refs: string[]
  origin?: 'baseline' | 'vm' | `app:${string}`; overrides_baseline?: boolean; drift?: number
}
export type VarMachine = {
  name: string; description: string; baseline: boolean; baseline_note: string
  modules: VarModule[]; warnings: string[]; vm: { key: string; value: unknown }[]
}
export type VarDoc = { key: string; type: string; help: string }
export type Variables = {
  settings: { key: string; value: unknown; help: string }[]
  baseline: { enabled: boolean; exclude: string[]; modules: VarModule[] }
  machines: VarMachine[]
  context: VarDoc[]; facts: VarDoc[]
}

// --- integrations (connections to external applications) ---
export type IntegrationCapability = 'dns' | 'txt' | 'proxy' | 'nas' | 'backup' | 'apps' | 'watch' | 'energy' | string
export type DnsRecordType = 'A' | 'AAAA' | 'CNAME'
export type DnsRecordSpec = { name: string; type: DnsRecordType; value: string; ttl?: number | null }
/** the options of the free job steps `command`, `http` and `wait` */
export type CommandOpts = { run?: string; env?: Record<string, string>; timeout?: number }
export type HttpOpts = {
  url?: string; method?: 'GET' | 'HEAD' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'; headers?: Record<string, string>; body?: string
  expect?: (number | string)[]; contains?: string; verify?: boolean; timeout?: number
}
export type WaitOpts = { url?: string; host?: string; port?: number; expect?: (number | string)[]; verify?: boolean; timeout?: number; interval?: number }
/** the options of a job step `dns-record`: a value (an address or another name) or a machine whose address it follows */
export type DnsRecordOpts = { name: string; value?: string | null; vm?: string | null; type?: DnsRecordType | null; ttl?: number | null }
/** the options of a job step `dns-machines`; which machines is the host scope of the step */
export type DnsMachinesOpts = { pattern?: string; ttl?: number | null }
export type DnsMachines = { enabled: boolean; hosts: HostScope; pattern: string; ttl?: number | null }
/** config of every DNS connection; providers add their own keys (unifi: site, api; cloudflare: zone_id, proxied) */
export type DnsConfig = { zone: string; records: DnsRecordSpec[]; machines: DnsMachines } & Record<string, unknown>
export type Integration = {
  id: string; name: string; type: string; endpoint: string
  credentials: { secret?: string | null; username?: string | null }
  tls: { verify: boolean; ca?: string | null }
  enabled: boolean
  config: Record<string, unknown>
}
/** How the last run or connection test ended. Whether the service answers is its health. */
export type IntegrationStatus = { ok: boolean; message: string; checked: number }
/** Whether an external service answers. failing: one failure so far; stale: not asked for too long, so it says nothing about now. */
export type IntegrationHealth = {
  state: 'ok' | 'failing' | 'down' | 'unknown'; kind: string | null; message: string
  checked: number; since: number; last_ok: number | null; stale: boolean; next: number | null
}
export type NasAlert = { id?: string | null; level: string; text: string; since: number | null }
/** An app that another system deploys (deployz). `group`: prod or dev; `update`: the version that is ready, true for one without a name. */
export type DeployedApp = {
  id: string; name: string; group: string; description: string; icon: string; url: string; manage_url: string; status: string; message: string
  version: string; update: string | true | null; host: string; state: MapState
  deployment: { status: string; version: string; started: number | null; finished: number | null } | null
}
/** What such a system said last. `version` and `message` are about itself. */
export type Deployed = { checked: number; version: string; message: string | null; items: DeployedApp[] }
export type DnsStatus = 'ok' | 'create' | 'update' | 'conflict' | 'delete' | 'foreign'
export type DnsCounts = Record<DnsStatus, number>
export type DnsItem = {
  name: string; type: DnsRecordType; status: DnsStatus
  want: string | null; want_ttl: number | null; have: string | null; have_ttl: number | null; have_type?: string
  owned: boolean; source: string | null; job?: string | null; note: string
}
export type DnsNote = { vm?: string; name?: string; note: string }
export type DnsReport = {
  checked: number; mode: 'check' | 'apply'; ok: boolean; error: string | null; zone: string | null
  items: DnsItem[]; notes: DnsNote[]; counts: DnsCounts; changed: number; failed: number
}
export type IntegrationOut = Integration & {
  label: string; capabilities: IntegrationCapability[]; status: IntegrationStatus | null
  health: IntegrationHealth | null; alerts: NasAlert[]
  /** why the alerts could not be read last time; `alerts` are then from before */
  alerts_error?: string | null
  /** the apps behind a connection with the capability `apps`; null before the first look and for every other one */
  deployed?: Deployed | null
  dns_counts: DnsCounts | null; dns_checked: number | null
  proxy_counts: ProxyCounts | null; proxy_checked: number | null
  nas_counts: NasCounts | null; nas_checked: number | null
  pbs_counts: PbsCounts | null; pbs_checked: number | null
  /** only in the answer with ?uses=true */
  uses?: IntegrationUses | null
}
/** What depends on a connection: how many records, proxy hosts and folders are wanted there, and who names it. */
export type IntegrationUses = {
  dns: number; proxy: number; nas: number; meters: number; machines: string[]; backups: boolean
  /** why the numbers are not known */
  unread: string | null
  jobs: { id: string; name: string }[]; apps: { id: string; name: string }[]; certificates: { id: string; name: string }[]
}
export type IntegrationDetail = IntegrationOut & {
  dns: DnsReport | null
  owned: { name: string; type: string; value: string }[]
  desired: { name: string; type: DnsRecordType; value: string; ttl: number | null; source: string; job?: string | null }[]
  notes: DnsNote[]
  /** the job whose step wants a record for every machine */
  machines_job?: string | null
}
export type IntegrationType = {
  type: string; label: string; capabilities: IntegrationCapability[]; products: string
  credentials_help: string; permissions: string; needs_username: boolean; default_endpoint: string; https_only: boolean
  /** 'tcp': also tcp://host:port */
  schemes: string[]; takes_credentials: boolean
  /** what installs this product from the hub */
  hub_modules: string[]; hub_app_sets: string[]
  config_schema: { properties?: Record<string, { type?: string; description?: string; default?: unknown; enum?: string[]; title?: string }> }
}
export type IntegrationTest = { ok: boolean; message: string; kind: string | null; checked: number }

// --- proxy hosts of a proxy connection (Nginx Proxy Manager) ---
/** One entry of config.proxy_hosts. Exactly one of forward_host and vm; certificate: a secret-store name or npm:<id or name>. */
export type ProxyHostSpec = {
  domains: string[]; scheme: 'http' | 'https'; forward_host?: string | null; vm?: string | null; forward_port: number
  certificate?: string | null
  ssl_forced: boolean; http2: boolean; hsts: boolean; hsts_subdomains: boolean
  block_exploits: boolean; websockets: boolean; caching: boolean
  access_list?: string | null; advanced_config: string; enabled: boolean
}
/** the options of a job step `proxy-host`: what is left out has its default */
export type ProxyHostOpts = Partial<ProxyHostSpec> & Pick<ProxyHostSpec, 'domains' | 'forward_port'>
export type ProxyConfig = { proxy_hosts: ProxyHostSpec[] }
export type ProxyStatus = 'ok' | 'create' | 'update' | 'conflict' | 'error' | 'delete' | 'foreign'
export type ProxyCounts = Record<ProxyStatus, number>
export type ProxyChange = { field: string; have: unknown; want: unknown }
export type ProxyItem = {
  key: string; domains: string[]; status: ProxyStatus; id: number | null; owned: boolean
  target: string; vm: string | null; certificate: string | null; enabled: boolean
  changes: ProxyChange[]; note: string; unmapped: string[]; app?: string | null; job?: string | null
}
export type ProxyCertItem = {
  secret: string | null; status: 'ok' | 'upload' | 'replace' | 'error' | 'remove'; id: number | null
  fingerprint: string | null; expires: number | null; note: string
}
export type ProxyReport = {
  checked: number; mode: 'check' | 'apply'; ok: boolean; error: string | null
  items: ProxyItem[]; certificates: ProxyCertItem[]; counts: ProxyCounts; changed: number; failed: number
}
export type ProxyDetail = {
  id: string; report: ProxyReport | null
  desired: (ProxyHostSpec & { key: string; address: string | null; error: string | null; app?: string | null; job?: string | null })[]
  owned: { id: number; domains: string[] }[]
  certificates: Record<string, { id: number; fingerprint: string; not_after: number }>
}
export type ProxyOptions = {
  certificates: { id: number; name: string; custom: boolean; domains: string[]; expires: number | null; secret: string | null; ref: string }[]
  access_lists: string[]
}
export type ProxyImportEntry = {
  id: number; key: string; domains: string[]; action: 'add' | 'update' | 'same' | 'conflict'; job: string | null
  host: ProxyHostSpec | null; current: ProxyHostSpec | null; unmapped: string[]; conflicts: string[]
  owned: boolean; target: string; enabled: boolean; certificate: string | null
}
export type ProxyNotImported = { kind: string; id: number; domains: string[] }

// --- datasets and shares of a NAS connection (TrueNAS; integrations/nas.py, engine/nas.py) ---
export type NasDatasetSpec = {
  name: string; kind: 'filesystem' | 'volume'; comment: string; compression: 'inherit' | 'off' | 'lz4' | 'zstd'
  quota_gib?: number | null; size_gib?: number | null; sparse: boolean; preset: 'generic' | 'nfs' | 'smb' | 'multiprotocol'
}
export type NasNfsSpec = {
  path: string; comment: string; machines: string[]; clients: string[]; networks: string[]; everyone: boolean; readonly: boolean
  access: 'squash' | 'root' | 'all'; map_user?: string | null; map_group?: string | null; enabled: boolean
}
export type NasSmbSpec = {
  name: string; path: string; comment: string; readonly: boolean; browsable: boolean
  purpose: 'default' | 'multiprotocol' | 'timemachine'; enabled: boolean
}
export type NasConfig = { datasets: NasDatasetSpec[]; nfs: NasNfsSpec[]; smb: NasSmbSpec[]; manage_services: boolean }
export type NasShareKind = 'dataset' | 'nfs' | 'smb'
export type NasStatus = ProxyStatus
export type NasCounts = Record<NasStatus, number>
export type NasItem = {
  kind: NasShareKind | 'service'; key: string; status: NasStatus; id: number | null; owned: boolean
  /** The job whose step `nas-share` wants it; null: the connection does. */
  job?: string | null
  changes: ProxyChange[]; note: string; unmapped: string[]
  path?: string | null; comment?: string; readonly?: boolean; enabled?: boolean; clients?: string[]; access?: string
  type?: 'filesystem' | 'volume'; size?: number | null; quota?: number | null; used?: number; available?: number
  encrypted?: boolean; locked?: boolean
}
export type NasReport = {
  checked: number; mode: 'check' | 'apply'; ok: boolean; error: string | null
  items: NasItem[]; counts: NasCounts; changed: number; failed: number
}
/** The options of a job step `nas-share`: one folder on the NAS and how it is shared. */
export type NasFolder = {
  path: string; dataset?: boolean; comment?: string; quota_gib?: number | null; compression?: NasDatasetSpec['compression']; preset?: NasDatasetSpec['preset'] | null
  nfs?: Partial<Omit<NasNfsSpec, 'path' | 'comment'>> | null; smb?: Partial<Omit<NasSmbSpec, 'path' | 'comment'>> | null
}
export type NasDetail = {
  id: string; report: NasReport | null; nfs: { path: string; hosts: string[]; error: string | null }[]
  steps?: { job: string; step: string; options: NasFolder }[]
}
export type NasPool = {
  name: string; status: string | null; healthy: boolean; warning: boolean; detail: string | null
  used: number | null; available: number | null; raw_size: number | null; raw_allocated: number | null; fragmentation: number
  scan: { kind: string; state: string; percentage: number | null; errors: number | null; ended: number | null } | null
}
/** GET /api/integrations/{id}/nas/overview: a part that could not be read is null and named in notes. */
export type NasOverview = {
  read: number; version: string; notes: string[]
  system: { hostname: string; model: string | null; cpu: string | null; cores: number | null; memory: number | null; uptime: number | null; loadavg: number[] } | null
  pools: NasPool[] | null
  disks: { name: string; model: string; serial: string | null; size: number | null; type: string | null; pool: string | null; temperature: number | null }[] | null
  alerts: { level: string; text: string; since: number | null }[] | null
  load: { cpu: number | null; memory_available: number | null; disks: Record<string, { read: number; write: number }>; seconds: number } | null
  update: { available: string | null; url: string | null; error: string | null } | null
}

/** GET /api/nas-shares: the NFS shares of every NAS. `open`: may the machine asked about mount it (null = none was named)? */
export type NasShareOffer = {
  connection: string; nas: string; path: string; source: string; readonly: boolean; managed: boolean; comment: string
  state: 'shared' | 'planned' | 'disabled'; open: 'yes' | 'pending' | 'no' | 'unknown' | null
}
export type NasShareOffers = { nas: { id: string; name: string; pools: string[]; error: string | null }[]; shares: NasShareOffer[]; problem?: string | null }
/** GET /api/nas-updates: updates of the NAS itself, which are installed on the NAS */
export type NasUpdate = { id: string; name: string; version: string | null; available: string | null; url: string | null; error: string | null; checked: number | null }

// --- backups of Proxer itself (own_backup_api.py, nasbackup.py) ---
/** GET /api/own-config: the configuration of the Proxer service itself (proxer/ownconfig.py). */
export type OwnConfigEntry = {
  name: string; default: string; value: string; saved: string
  source: 'default' | 'file' | 'installer' | 'environment'; pending: boolean; live: boolean
}
export type OwnConfigFact = { group: 'service' | 'paths' | 'secrets'; label: string; name: string | null; value: string; how: string; source: string | null }
export type WebCertInfo = { names: string[]; subject: string; issuer: string; self_signed: boolean; not_before: number; not_after: number; sha256: string }
export type OwnConfig = {
  file: string; writable: boolean; problem: string | null; entries: OwnConfigEntry[]; others: string[]; pending: string[]
  facts: OwnConfigFact[]
  certificate: { file: string; key_file: string; info: WebCertInfo | null; pending: boolean; problem: string | null } | null
  restart: { problem: string | null; runs: number }
}
export type OwnBackupTarget = { nfs: string; keep: number }
export type OwnBackup = {
  local: { folder: string; count: number; newest: { file: string; time: number; size: number; encrypted: boolean } | null }
  encrypted: boolean; target: OwnBackupTarget
  /** the connection and dataset of the target, when it is a share of a connection */
  managed?: { nas: string; dataset: string } | null
  last: { target: string; checked: number; ok: boolean; error: string | null; file: string | null; size: number | null; copies: number | null } | null
}

// --- backups of the machines (backups_api.py, engine/backups.py, integrations/pbs.py) ---
export type PbsKeep = { last: number; daily: number; weekly: number; monthly: number; yearly: number }
export type PbsCounts = Record<'ok' | 'create' | 'update' | 'conflict' | 'foreign', number>
export type PbsItem = { kind: 'datastore' | 'prune' | 'verify'; key: string; status: keyof PbsCounts; changes: { field: string; current: unknown; desired: unknown }[]; note: string }
export type PbsReport = { checked: number; mode: 'check' | 'apply'; ok: boolean; error: string | null; items: PbsItem[]; counts: PbsCounts; changed: number }
export type BackupState = 'ok' | 'overdue' | 'failed' | 'missing' | 'unknown' | 'none'
export type MachineBackup = { vmid: number; time: number; storage: string; volid: string; size: number | null; verified: 'ok' | 'failed' | null; protected: boolean; notes: string | null }
export type BackupMachine = {
  name: string; vmid: number | null; node?: string | null; state: BackupState; server: boolean; last: MachineBackup | null; count: number
  backups: MachineBackup[]; jobs: { id: string; name: string; schedules: string[] }[]
}
export type BackupStorage = { storage: string; node: string; type: string; enabled: boolean; active: boolean; total: number | null; used: number | null; error: string | null
  /** the nodes that can use it right now */
  nodes?: string[] }
/** GET /api/backups */
export type BackupOverview = {
  checked: number; error: string | null; warn_hours: number; machines: BackupMachine[]; storages: BackupStorage[]
  connections: { id: string; name: string; storage: string; datastore: string; machine: string | null; endpoint: string }[]
  /** null for accounts that are limited to some machines */
  proxmox_jobs?: ProxmoxJobs | null
}
/** The backup jobs Proxer keeps in Proxmox. own: schedules Proxer starts itself, and why. command: what root runs on the
 *  Proxmox host so that Proxer may write such jobs. */
export type ProxmoxJobs = {
  enabled: boolean; state: 'ok' | 'off' | 'none' | 'rights' | 'error'; error: string | null; checked: number | null; command: string | null
  jobs: { id: string; job: string; schedule: string; storage: string; machines: string[]; enabled: boolean }[]
  own: { job: string; why: string }[]
}
/** GET /api/restore-tests (restore_api.py); result null: it still runs. */
export type RestoreTestBrief = {
  id: string; machine: string; state: 'running' | 'held' | 'cleanup' | 'done'; result: 'passed' | 'partial' | 'failed' | 'error' | null
  summary: string; started: number; finished: number | null; ready_seconds: number | null; hold_until: number | null
  leftover: string | null; job: string | null; actor: string | null; backup_time?: number | null
}
/** network: what is missing before a test can run; command: what root runs on the Proxmox host to set it up. */
export type RestoreTestList = { network: string | null; command: string | null; tests: RestoreTestBrief[] }
export type RestoreCheck = { name: string; status: string; detail: string; seconds?: number }
export type RestoreTest = RestoreTestBrief & {
  backup: { time: number; storage: string } | null; copy: { vmid: number } | null; missing_disks: string[]
  steps: RestoreCheck[]; checks: RestoreCheck[]; notes: { time: number; author: string; text: string }[]; markdown: string
}
export type RestoreLook = 'services' | 'log' | 'disks' | 'ports' | 'docker' | 'container-log' | 'files'
export type PbsRun = { state: string | null; ended: number | null; next: number | null; schedule: string | null }
/** GET /api/backups/servers/{id}; dedup: how many times the stored size the backups would need without deduplication. */
export type BackupServer = {
  read: number; version: string; command: string; report: PbsReport | null
  /** How many backups stay, and the job that says so (null: the connection does). */
  keep: PbsKeep; rules_job: string | null
  node: { cpu?: number; memory?: { total: number; used: number }; uptime?: number }
  runs: Record<'gc' | 'prune' | 'verify', PbsRun | null>
  datastore: { name: string; total: number | null; used: number | null; available: number | null; stored: number; data: number; dedup: number | null }
}
export type BackupStep = {
  id: string; where: string; title: string; state: 'done' | 'todo' | 'waiting' | 'error'; note: string
  action: { kind: 'job'; job: string } | { kind: 'run'; action: JobAction; target: string | null } | { kind: 'command'; command: string; secret: string | null } | { kind: 'link'; href: string } | null
}
export type BackupGuide = { id: string; name: string; steps: BackupStep[]; job: string | null; done: boolean }
/** GET /api/backups/setup */
export type BackupSetup = {
  setups: BackupGuide[]; nas: { id: string; name: string; pools: string[] }[]
  /** Where a new machine goes when nothing else is said, and whether its image is built. */
  place: { node: string; storage: string; bridge: string; image: string; image_ready: boolean }
  /** Without a backup server: per storage of Proxmox that may hold backups, what lets Proxer write them there. */
  storage_commands?: Record<string, string>
}
export type BackupSetupIn = {
  machine: { name: string; address: string; gateway: string | null; bridge?: string | null; vlan?: number | null; node?: string | null; storage?: string | null }
  nas?: string; dataset?: string; quota_gib?: number | null; nfs?: string; schedule: string; keep: PbsKeep
}

// --- certificates (models.Certificate, engine/certs.py status) ---------------------------------
export type Certificate = {
  id: string; description: string; domains: string[]; email: string | null; dns: string
  secret: string; secret_env: string; key_type: 'ecdsa' | 'rsa'; staging: boolean; profile: string | null
  server: string | null; server_ca: string | null
  renew_days_before: number; propagation_seconds: number; propagation_check: boolean; enabled: boolean; deploy: string | null
}
export type CertificateState = 'valid' | 'expiring' | 'expired' | 'failed' | 'never'
export type CertificateStatus = {
  state: CertificateState; not_before: number | null; not_after: number | null; days_left: number | null
  next_renewal: number | null; last_attempt: number | null; last_success: number | null
  result: 'issued' | 'renewed' | 'unchanged' | 'failed' | null; error: string; job: string | null
  issuer: string | null; dns_names: string[]; serial: string | null; staging: boolean | null
  deploy_pending: string | null; deploy_job: string | null; deploy_error: string
}
export type CertificateOut = Certificate & { secret_name: string; status: CertificateStatus }

/** GET /api/update: the read-only check before an update of Proxer itself. */
export type UpdateRelease = {
  version: string; name: string; published: string | null; url: string | null; notes_available: boolean
  sections: { title: string; items: { text: string; item: boolean }[] }[]  // plain text, `item`: of a list; without the breaking changes
  breaking: string[]
}
/** `unknown`: the notes of the releases in `unread` could not be read. `mark` names this list when the update is started. */
export type UpdateBreaking = { state: 'none' | 'some' | 'unknown'; items: { version: string; text: string }[]; unread: string[]; mark: string }
export type UpdateStatus = {
  installed: { version: string; commit: string | null }
  source: { kind: 'git' | 'local' | 'unknown'; repo: string | null }
  follows: { kind: 'latest' | 'release' | 'branch' | 'unknown'; value: string | null }
  remote: { checked: boolean; ok: boolean; at: string | null; error: string | null; latest: string | null; possible: boolean }
  target: { version: string | null; state: 'current' | 'update' | 'newer_installed' | 'branch' | 'local' | 'unknown'; detail: string }
  changes: { available: boolean; releases: UpdateRelease[]; compare_url: string | null; reason: string; breaking: UpdateBreaking }
  disk: { available: boolean; volumes: { paths: string[]; uses: string[]; free: number; total: number; low: boolean }[]; needed: number; basis: string; reason: string }
  rollback: { available: boolean; points: { name: string; version: string; created: string; size: number | null }[]; reason: string }
  host: { available: boolean; reason: string }
  procedure: { steps: { where: string; command: string; what: string }[]; docs: string }
  /** whether an admin can start it in the web UI now, and why not */
  start: { possible: boolean; blockers: { id: string; text: string }[] }
}
/** GET /api/update/run (admins): how the update started in the web UI goes, or how the last one went. Times in seconds. */
export type UpdateRun = {
  state: 'idle' | 'requested' | 'running' | 'succeeded' | 'failed' | 'refused' | 'interrupted'
  from: string | null; to: string | null; started: number | null; finished: number | null
  step: string; error: string; rollback: 'none' | 'done' | 'failed'
  /** the rollback point of this update, '' when it has none or was put back */
  point: string
  installed: string; log: string
}

/** GET /api/open-changes: what is saved but not rolled out yet (proxer/openchanges.py). */
export type OpenChange =
  | { area: 'proxmox'; field: string; from?: unknown; to?: unknown }
  | { area: 'guest'; module: string; what: 'added' | 'inputs' | 'module' | 'secret'; part?: 'baseline' | 'own' | `app:${string}` }
export interface OpenMachine { name: string; kind: 'new' | 'changed' | 'removed'; type: 'vm' | 'container' | 'host'; changes: OpenChange[] }
/** `baseline`: the machines a run of the baseline reaches, and those of them where something of it is not rolled out. */
export interface OpenChanges { count: number; machines: OpenMachine[]; baseline?: { machines: string[]; outdated: string[] } }

/** GET /api/states (states.py): the one state of every machine and every app. */
export type StateId = 'new' | 'incomplete' | 'changes' | 'restart' | 'no_access' | 'ready' | 'unmanaged' | 'leftover'
export type NextStep = 'manage' | 'rollout' | 'access' | 'continue' | 'restart' | 'remove'
type StateOut = { state: StateId; reason: string; next: NextStep | null; busy: { run: string; action: string } | null; run: string | null }
/** `run`: the one that did not finish, `module` and `step`: where it stopped. `power`: what Proxmox says, null when unknown or for a host. */
export type MachineState = StateOut & {
  name: string; kind: 'vm' | 'container' | 'host'; appliance: boolean; power: string | null; module: string | null; step: string | null; vmid?: number | null
  /** how many changes wait, in the state `changes` */
  changes?: number
  /** why it has to be rebooted, whatever its state; updates: the part from installed updates */
  restart?: { reason: string; updates: string | null } | null
}
export type AppState = StateOut & { id: string; machine: string; changes?: number }
export type States = { proxmox: boolean; machines: MachineState[]; apps: AppState[] }

/** Where the database of an app is; fixed with the first save. */
export type DatabaseChoice = { use: 'bundled' | 'existing' | 'new'; machine?: string; container?: string; engine?: string | null; port?: number | null }
export type AppAddress = { name: string; dns: string; proxy: string; target: string; certificate: string; access_list: string | null }
/** One installation of an app set on a machine: apps/<id>.yaml (docs/app-sets.md). */
export type AppSpec = {
  id: string; name: string; set: string; version: string; machine: string; values: Record<string, unknown>
  needs: { database?: DatabaseChoice | null }; address: AppAddress
  images?: Record<string, string>  // versions of its own, newer than those of the set
}
/** GET /api/apps. `running`: the version that is installed, null before the first app-install. `update`: a newer one in the workspace.
 * `switched_off`: modules its answers switched off that are still on the machine.
 * `backed_up`: an earlier try of the update that waits made its backup, the next one uses it. */
export type AppOut = {
  app: AppSpec; name: string; running: string | null; url: string; problem: string; modules: string[]; shared: string[]; update: string | null
  switched_off?: string[]; backed_up?: boolean; secrets_set: string[]; own_images?: string[]; status: 'ok' | 'failed' | 'unknown' | 'none'; checks: (ServiceCheck & { machine: string })[]
  last_run: { id: string; action: JobAction; status: JobStatus; created: number; waiting?: boolean } | null
}
export type AppsReport = { apps: AppOut[]; broken: Record<string, string> }
/** GET /api/app-sets: one version of a set in the workspace. */
export type AppSetOut = {
  id: string; version: string; errors: string[]; warnings?: string[]; used_by: string[]; state: HubState | 'own'
  name: string; description: string; category: string; icon: string; homepage: string; min_proxer: string
}
export type AppSetSpec = {
  notes: string; ask: Record<string, Omit<ModuleInput, 'type'> & { type: InputType | 'storage' }>
  needs: { database: { engine: string[]; options: string[] } | null }; publish: object | null; secrets: Record<string, unknown>
  machine: MachineSize | null
}
export type MachineSize = { cores: number; memory_mb: number; root_gb: number }
export type AppSetDetail = AppSetOut & { set: AppSetSpec | null; versions: string[] }
/** Something at the app's address on a connection: ok, create, update, conflict or error. */
export type AddressItem = { status: string; note?: string }
/** POST /api/apps/preview: what saving and installing means. Nothing is changed. */
export type AppPreview = {
  app: AppSpec; set: { id: string; version: string; name: string }; ok: boolean; errors: string[]; warnings: string[]
  modules: { module: string; machine: string; name: string; state: 'app' | 'add' | 'present' | 'remove' | 'stays'; from_hub: boolean; steps: string[] }[]
  address: { url: string; name: string; dns?: AddressItem | null; proxy?: AddressItem | null; conflicts?: string[] }
  certificate: object | null; install_from_hub: string[]
  services: { module: string; service: string; image: string; ports: string[]; risks: string[] }[]
  secrets: { name: string; generate: boolean; exists: boolean | null }[]; file: string
  takes_over?: AppTakeOver | null
  /** the machine that is made with it, as it will be saved */
  new_machine?: VM | null
}
/** Modules the machine has in its own list and a new app would take over. `confirm`: changes that need a yes, by `name`. */
export type AppTakeOver = {
  modules: { module: string; machine: string }[]; values: Record<string, unknown>; confirm: string[]
  changes: { name: string; module: string; input: string; label: string; old: unknown; new: unknown; secret: boolean; confirm: boolean }[]
  secrets: { name: string; module: string; input: string; state: 'kept' | 'new' | 'earlier' }[]
}
export type AppPlace = {
  machine: string; kind: 'vm' | 'container' | 'host'; runs: boolean; docker: string | null; free_gb: number | null; memory_free_mb: number | null
  asked: number | null; fits: boolean; notes: string[]
}
/** POST /api/apps/offers: what is there already that an app of the set can use, the suggestion first. */
export type AppOffers = {
  machine: string; machines: AppPlace[]; new_machine: MachineSize | null
  needs: { database?: { choice: DatabaseChoice; label: string; ok: boolean; notes: string[] }[] }
  storage: Record<string, { value: string; label: string; ok: boolean; notes: string[] }[]>
  address: {
    dns: { connection: string; zone: string; have: { name: string; type: string; value: string }[]; error: string }[]
    proxy: { connection: string; address: string | null; host: { id: number; domains: string[]; target: string } | null; error: string }[]
    certificates: { certificate: string; name: string; proxy: string | null; domains: string[]; expires: unknown }[]
    new_certificate: { dns: string; zone: string }[]
  } | null
}
export const emptyAddress = (): AppAddress => ({ name: '', dns: '', proxy: '', target: '', certificate: '', access_list: null })

/** The AI mode and whether its model answers. `on`: only the switch was asked for. The model is in Proxer's own container; `machine`: still on
 *  this one, which 0.33 made; `old_machine`: that one is not needed any more. `blocked`: why it cannot run, and the command that helps. */
export type AiState = {
  enabled: boolean; machine: string | null; state: 'off' | 'stopping' | 'starting' | 'ready' | 'failed' | 'on'
  error: string; step: string; run: string | null; old_machine: string | null; blocked: { text: string; command: string } | null
  /** the model stays in memory when nobody asks; `slow`: with more cores it would answer faster, and the command for that */
  keep_loaded: boolean; slow: { text: string; command: string } | null
}
export type ChatLink = { text: string; href: string }
export type ChatCell = string | number | null | ChatLink
/** A list from Proxer next to an answer. Without `columns` the rows are label and value. */
export type ChatTable = { title: string; columns: string[]; rows: ChatCell[][]; href: string; note: string }
export type ChatField = {
  key: string; label: string; value: string | number | null; by: 'you' | 'proxer'; kind: 'text' | 'number' | 'choice'
  options: { value: string; label: string }[]; editable: boolean; was: string | number | null; unit: string
}
export type ChatCard = {
  id: string; kind: string; title: string; action: string; machine: string | null; fields: ChatField[]
  notes: string[]; warnings: string[]; links: { label: string; href?: string; doc?: string }[]
  /** the name of the machine has to be typed */
  danger: boolean
  /** it can go on in the form of the machine or the app, and (`only_form`) it has to */
  form: boolean; only_form: boolean
  state: 'open' | 'working' | 'running' | 'done' | 'failed' | 'dismissed' | 'info'
  error: string; run: string | null; href: string
  /** a text for a large model, to copy: what this one cannot do */
  prompt: string
  /** the title of the card that has to be settled first */
  after: string | null
}
export type ChatEntry = { role: 'user' | 'assistant' | 'error'; text: string; at: number; cards: ChatCard[]; tables?: ChatTable[]; docs?: { title: string; text: string; href: string }[] }
/** `busy`: what the model is doing, null when it waits for a question. */
export type Chat = { busy: string | null; since: number | null; entries: ChatEntry[] }

/** The page Optimization (GET /api/sizing). `memory.exact` false: the file cache of the VM is counted too. */
export type SizingMachine = {
  name: string; type: 'vm' | 'container'; node: string | null; state: 'smaller' | 'larger' | 'mixed' | 'fits' | 'early' | 'unknown'; cores: number; memory_mb: number
  suggested: { cores: number | null; memory_mb: number | null } | null; reasons: string[]; days: number
  cpu: { mean: number; high: number; busy: number } | null
  memory: { mean: number; high: number; exact: boolean; days: number } | null; memory_open: boolean
  measured: { at: number | null; error: string | null } | null; problem: string | null
  /** [start, cores used in the mean, at the most, memory GB at the most] */
  history: [number, number | null, number | null, number | null][]
}
export type SizingReport = {
  error: string | null; window_days: number; min_days: number; interval_min: number; machines: SizingMachine[]
  free: { memory_mb: number; cores: number }; more: { memory_mb: number; cores: number }
}
