import type { AuthStatus, CatalogApp, Check, Commit, Info, Job, JobAction, Settings, StatusReport, VM, VMOut } from './types'

/** Fired when the API answers 401, so the app can show the login page. */
export const UNAUTHORIZED = 'proxer:unauthorized'

async function req<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (res.status === 401 && !url.startsWith('/api/auth/')) window.dispatchEvent(new Event(UNAUTHORIZED))
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    try {
      const data = await res.json()
      if (typeof data.detail === 'string') msg = data.detail
      else if (Array.isArray(data.detail))
        msg = data.detail.map((d: { loc: string[]; msg: string }) => `${d.loc.slice(1).join('.')}: ${d.msg}`).join('; ')
    } catch { /* not json */ }
    throw new Error(msg)
  }
  return res.json()
}

export const api = {
  authStatus: () => req<AuthStatus>('GET', '/api/auth/status'),
  login: (password: string) => req<{ ok: boolean }>('POST', '/api/auth/login', { password }),
  logout: () => req<{ ok: boolean }>('POST', '/api/auth/logout', {}),
  changePassword: (current: string, next: string) =>
    req<{ ok: boolean }>('POST', '/api/auth/password', { current, new: next }),
  info: () => req<Info>('GET', '/api/info'),
  catalog: () => req<CatalogApp[]>('GET', '/api/catalog'),
  settings: () => req<Settings>('GET', '/api/settings'),
  saveSettings: (s: Settings) => req<Settings>('PUT', '/api/settings', s),
  vms: () => req<VMOut[]>('GET', '/api/vms'),
  vm: (name: string) => req<VMOut>('GET', `/api/vms/${encodeURIComponent(name)}`),
  saveVm: (vm: VM) => req<VMOut>('PUT', `/api/vms/${encodeURIComponent(vm.name)}`, vm),
  deleteVm: (name: string) => req<{ ok: boolean }>('DELETE', `/api/vms/${encodeURIComponent(name)}`),
  status: () => req<StatusReport>('GET', '/api/status'),
  vmStatus: (name: string) => req<StatusReport>('GET', `/api/vms/${encodeURIComponent(name)}/status`),
  checkProxmox: () => req<{ ok: boolean; error?: string; version?: string; release?: string }>('GET', '/api/proxmox/check'),
  doctor: () => req<Check[]>('GET', '/api/doctor'),
  preview: (vm: VM) => req<Record<string, string>>('POST', '/api/preview', vm),
  files: () => req<string[]>('GET', '/api/files'),
  file: (path: string) => req<{ path: string; content: string }>('GET', `/api/files/content?path=${encodeURIComponent(path)}`),
  history: () => req<Commit[]>('GET', '/api/history'),
  jobs: () => req<Job[]>('GET', '/api/jobs'),
  job: (id: string) => req<Job & { log: string[] }>('GET', `/api/jobs/${id}`),
  startJob: (action: JobAction) => req<Job>('POST', '/api/jobs', { action }),
}
