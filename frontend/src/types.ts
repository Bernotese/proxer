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
export type Info = { version: string; workspace: string; secrets_file: string; secrets_present: boolean }

export const emptyVM = (): VM => ({
  name: '', description: '', template: 'debian-12', cores: 2, memory_mb: 2048,
  disk: { size_gb: 32 }, network: { mode: 'dhcp' }, user: 'proxer', ssh_keys: [], tags: [],
  started: true, apps: [{ id: 'base', vars: {} }],
})
