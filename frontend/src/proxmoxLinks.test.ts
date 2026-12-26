import { describe, expect, it } from 'vitest'
import { proxmoxLinks } from './proxmoxLinks'
import type { VMStatus } from './types'

const st = { found: true, vmid: 120, node: 'pve2' } as VMStatus

describe('proxmoxLinks', () => {
  it('knows containers, and takes only the origin of the address', () => {
    expect(proxmoxLinks('https://pve.lab:8006/api2/json', st, { type: 'container', name: 'dns' })).toEqual({
      page: 'https://pve.lab:8006/#v1:0:=lxc%2F120:4:::::::',
      console: 'https://pve.lab:8006/?console=lxc&xtermjs=1&vmid=120&vmname=dns&node=pve2&resize=off',
    })
  })

  it('gives nothing without an address it can use, or for a machine that is not there', () => {
    const vm = { type: 'vm' as const, name: 'web' }
    for (const bad of ['', 'pve', 'javascript:alert(1)']) expect(proxmoxLinks(bad, st, vm)).toBeNull()
    expect(proxmoxLinks('https://pve.lab:8006', { ...st, found: false }, vm)).toBeNull()
    expect(proxmoxLinks('https://pve.lab:8006', undefined, vm)).toBeNull()
  })
})
