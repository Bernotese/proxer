export type AppVar = { key: string; label: string; type: 'string' | 'bool' | 'int' | 'list' | 'secret'; default: unknown }
export type CatalogApp = { id: string; name: string; description: string; category: string; vars: AppVar[] }

export type AppSelection = { id: string; vars: Record<string, unknown> }
export type VM = {
  name: string
  description: string
  node?: string | null
  vmid?: number | null
  template: string
  cores: number
  memory_mb: number
  disk: { size_gb: number; storage?: string | null }
  network: { bridge?: string | null; vlan?: number | null; mode: 'dhcp' | 'static'; address?: string | null; gateway?: string | null }
  user: string
  ssh_keys: string[]
  tags: string[]
  started: boolean
  apps: AppSelection[]
}
export type VMOut = { vm: VM; secrets_set: string[]; address: string | null }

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
  ansible_user: string
  default_ssh_keys: string[]
  templates: Record<string, Template>
}

export type JobAction = 'plan' | 'apply' | 'configure' | 'deploy' | 'destroy'
export type Job = { id: string; action: JobAction; status: 'queued' | 'running' | 'succeeded' | 'failed'; created: number; finished: number | null; lines: number }
export type Commit = { hash: string; author: string; date: string; subject: string }
export type Info = { version: string; workspace: string; secrets_file: string; secrets_present: boolean; ssh_public_key: string | null }
export type Check = { id: string; label: string; ok: boolean; detail: string; hint: string; warn_only: boolean }

export type AuthStatus = { auth_enabled: boolean; configured: boolean; logged_in: boolean; min_password: number }

export const emptyVM = (): VM => ({
  name: '', description: '', template: 'debian-12', cores: 2, memory_mb: 2048,
  disk: { size_gb: 32 }, network: { mode: 'dhcp' }, user: 'proxer', ssh_keys: [], tags: [],
  started: true, apps: [{ id: 'base', vars: {} }],
})
