export type InputType = 'string' | 'text' | 'bool' | 'int' | 'list' | 'secret' | 'choice'
export type ModuleInput = { type: InputType; label: string; help: string; default: unknown; options: string[]; required: boolean }
export type Module = {
  id: string; name: string; description: string; category: string; version: number; os: string[]; requires: string[]
  order: number; inputs: Record<string, ModuleInput>; steps: string[]; source: 'builtin' | 'workspace'; errors: string[]
}
export type ModuleDetail = Module & { yaml: string; files: string[] }

export type ModuleSelection = { id: string; inputs: Record<string, unknown> }
export type VM = {
  name: string
  description: string
  node?: string | null
  vmid?: number | null
  image: string
  cores: number
  memory_mb: number
  disk: { size_gb: number; storage?: string | null }
  network: { bridge?: string | null; vlan?: number | null; mode: 'dhcp' | 'static'; address?: string | null; gateway?: string | null }
  user: string
  ssh_keys: string[]
  tags: string[]
  started: boolean
  on_boot: boolean
  modules: ModuleSelection[]
  guest_drift: boolean
}
export type VMOut = { vm: VM; secrets_set: string[]; address: string | null; drift: number }

export type VMStatus = {
  found: boolean; vmid: number | null; node: string | null; status: string | null; uptime: number
  cpu: number; cpus: number; mem: number; maxmem: number; maxdisk: number; netin: number; netout: number
  ipv4: string[]; lock: string | null
}
export type StatusReport = { configured: boolean; ok: boolean; error: string | null; checked: number; vms: Record<string, VMStatus> }

export type Template = { label: string; vmid: number; node?: string | null }
export type Settings = {
  proxmox_endpoint: string
  proxmox_insecure: boolean
  default_node: string
  default_storage: string
  default_bridge: string
  ssh_user: string
  default_ssh_keys: string[]
  proxer_storage: string
  storage_mount: string
  template_vmid_min: number
  template_vmid_max: number
  drift_interval_min: number
  templates: Record<string, Template>
}

export type Change = {
  vm: string; kind: string; field: string | null; spec_field: string | null; current: unknown; desired: unknown
  note: string; destructive: boolean; vmid: number | null; status?: string
}
export type Plan = { checked: number; summary: Record<string, number>; changes: Change[] }
export type DriftItem = Partial<Change> & { level: 'infra' | 'guest'; vm: string; kind: string; module?: string; step?: string; note?: string }
export type Drift = { checked: number | null; ok: boolean; error: string | null; items: DriftItem[] }

export type ImageVersion = { vmid: number; name: string; node: string }
export type Image = {
  id: string; name: string; url: string; checksum_url?: string | null; checksum?: string | null
  os: 'ubuntu' | 'debian' | 'other'; packages: string[]; upgrade: boolean; keep: number; schedule?: string | null
  build_disk_gb?: number
  node?: string | null; storage?: string | null
}
export type ImageOut = Image & { versions: ImageVersion[] }

export type ScheduleAction = 'image-build' | 'drift' | 'configure' | 'apply' | 'backup' | 'updates' | 'upgrade'
export type Schedule = {
  id: string; cron: string; action: ScheduleAction; target?: string | null; enabled: boolean
  options?: Record<string, unknown>
}
export type ScheduleRow = Schedule & {
  next: number | null; error: string | null; builtin: boolean
  last: { due?: number; status?: string; job?: string; at?: number; error?: string } | null
}

// Update status per VM (engine/updates.py, GET /api/updates)
export type AptPackage = { name: string; current: string | null; candidate: string; origin: string; security: boolean }
export type ContainerStatus = 'current' | 'outdated' | 'recreate' | 'pinned' | 'local' | 'unknown'
export type UpdateContainer = {
  name: string; image: string; image_id: string; project: string | null; service: string | null; state: string
  status: ContainerStatus; note: string
}
export type UpdateStack = { name: string; status: string; working_dir: string | null; config_files: string[]; containers: string[]; outdated: number }
export type UpdateSummary = { packages: number; security: number; reboot: boolean; images_outdated: number; images_unknown: number }
export type UpdateReport = {
  vm: string; checked: number | null; host?: string | null; ok?: boolean; error?: string | null; os?: string
  apt_supported?: boolean; apt_error?: string | null; packages?: AptPackage[]; held?: string[]
  reboot_required?: boolean; reboot_packages?: string[]
  docker?: boolean; docker_error?: string | null; stacks?: UpdateStack[]; containers?: UpdateContainer[]
  summary?: UpdateSummary
  skipped?: string; skipped_at?: number  // the last check could not reach this VM
}

export type ApiToken = { name: string; created: number; last_used: number | null }
export type NodesInfo = { ok: boolean; error?: string; nodes?: Record<string, unknown>[]; storages?: { storage: string; content?: string }[]; bridges?: string[] }

export type JobAction = 'plan' | 'apply' | 'configure' | 'check' | 'deploy' | 'destroy' | 'drift' | 'image-build' | 'power'
  | 'updates' | 'upgrade'
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed'
export type Job = {
  id: string; action: JobAction; target: string | null; options: Record<string, unknown>; source: string
  status: JobStatus; created: number; finished: number | null; lines: number
}
export type JobEvent = { type: string; kind?: string; t: number; [k: string]: unknown }
export type JobFull = Job & { log: string[]; events: JobEvent[] }
export type Commit = { hash: string; author: string; date: string; subject: string }
export type Info = { version: string; workspace: string; secrets_file: string; secrets_present: boolean; ssh_public_key: string | null }
export type Check = { id: string; label: string; ok: boolean; detail: string; hint: string; warn_only: boolean }

export type AuthStatus = { auth_enabled: boolean; configured: boolean; logged_in: boolean; min_password: number }

export const emptyVM = (): VM => ({
  name: '', description: '', image: 'ubuntu-24.04', cores: 2, memory_mb: 2048,
  disk: { size_gb: 32 }, network: { mode: 'dhcp' }, user: 'proxer', ssh_keys: [], tags: [],
  started: true, on_boot: true, guest_drift: false, modules: [{ id: 'base', inputs: {} }],
})
