import type { VM, VMStatus } from './types'

/** The page and the console of a machine in Proxmox's own web interface; null while it is not known where it runs.
 *  `endpoint` is the address Proxer talks to (Settings), which Proxmox serves its interface on as well. The login is Proxmox's own. */
export function proxmoxLinks(endpoint: string | undefined, st: VMStatus | undefined, vm: Pick<VM, 'type' | 'name'>): { page: string; console: string } | null {
  if (!endpoint || !st?.found || !st.vmid || !st.node) return null
  let base: string
  try {
    const u = new URL(endpoint)
    if (u.protocol !== 'https:' && u.protocol !== 'http:') return null
    base = u.origin
  } catch { return null }
  const kind = vm.type === 'container' ? 'lxc' : 'qemu'
  const query = new URLSearchParams({
    console: kind === 'lxc' ? 'lxc' : 'kvm', [kind === 'lxc' ? 'xtermjs' : 'novnc']: '1', vmid: String(st.vmid), vmname: vm.name, node: st.node, resize: 'off',
  })
  return { page: `${base}/#v1:0:=${kind}%2F${st.vmid}:4:::::::`, console: `${base}/?${query}` }
}
