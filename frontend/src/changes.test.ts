import { describe, expect, it } from 'vitest'
import { changeValue, fieldLabel, fieldWord, partsOfChange } from './changes'

describe('what a field is called', () => {
  it.each([['memory_mb', 'Memory'], ['memory', 'Memory'], ['disk.size_gb', 'Disk'], ['networks[1]', 'Network card 2'], ['net1', 'Network card 2'], ['disks[0].size_gb', 'Data disk 1'],
    ['disk1_gb', 'Data disk 1'], ['container.volumes[/data].size_gb', 'Volume /data'], ['ssl_forced', 'Force SSL'], ['quota_gib', 'Quota']])('%s: %s', (f, want) => expect(fieldLabel(f)).toBe(want))

  it('keeps the name of a field it does not know, also one every object has', () => {
    expect(['numa_nodes', 'constructor', 'toString'].map(fieldLabel)).toEqual(['numa_nodes', 'constructor', 'toString'])
  })

  it('fits into a sentence', () => expect(['memory_mb', 'ssh_keys', 'cores', 'numa_nodes'].map(fieldWord)).toEqual(['memory', 'SSH keys', 'CPU cores', 'numa_nodes']))
})

describe('values', () => {
  it.each([
    ['memory_mb', 2048, 8192, '2 → 8 GB'], ['memory_mb', 512, 1024, '512 MB → 1 GB'], ['memory_mb', 1536, 2048, '1.5 → 2 GB'],
    ['memory_mb', 2047, 2048, '2047 → 2048 MB'], ['memory_mb', 2048, 2050, '2048 → 2050 MB'],  // never rounded until they look the same
    ['disk.size_gb', 32, 64, '32 → 64 GB'], ['quota_gib', null, 100, 'not set → 100 GiB'], ['disk.size_gb', 0, 8, '0 → 8 GB'],
    ['on_boot', true, false, 'On → Off'], ['started', false, true, 'Off → On'], ['storage', '', 'fast', 'not set → fast'], ['storage', null, 'fast', 'not set → fast'],
    ['cores', 0, 2, 'no limit → 2'], ['whatever', 0, false, '0 → Off'], ['access', 'squash', 'root', 'Normal → Root stays root'],
  ])('%s %s to %s', (f, a, b, want) => expect(changeValue(f, a, b)).toBe(want))

  it('a list by its entries: what came, what went, how many stayed', () => {
    expect(partsOfChange('tags', ['a', 'b', 'c'], ['b', 'c', 'd'])).toEqual([{ kind: 'list', added: ['d'], removed: ['a'], same: 2, note: '' }])
    expect(changeValue('tags', ['a'], [])).toBe('− a, now empty')
    expect(changeValue('tags', null, ['a'])).toBe('+ a')
    expect(changeValue('tags', ['a', 'a'], ['a'])).toBe('− a')
    expect(changeValue('tags', ['a', 'b'], ['b', 'a'])).toBe('a, b → b, a')  // only the order
    expect(changeValue('networks', ['10.0.0.0/24'], [])).toBe('− 10.0.0.0/24, now everyone')  // a share that opens up says so
  })

  it('an object without JSON, also in a list', () => {
    expect(changeValue('limits', { cpu: 1, io: { read: 5 } }, { cpu: 2, io: { read: 5 } })).toBe('− cpu: 1, + cpu: 2')
    expect(changeValue('ports', [{ port: 80 }], [{ port: 80 }, { port: 443, tls: true }])).toBe('+ port: 443, tls: On')
    expect(changeValue('limits', { a: 1 }, 5)).toBe('a: 1 → 5')
  })

  it('a network card part by part', () => {
    expect(changeValue('networks[0]', 'bridge=vmbr0,macaddr=BC:24:11:00:00:01,firewall=0', 'bridge=vmbr0,tag=20,firewall=1')).toBe('Firewall Off → On, VLAN not set → 20')
    expect(changeValue('networks[0]', 'ip=dhcp', 'ip=10.0.0.5/24,gw=10.0.0.1')).toBe('Address DHCP → 10.0.0.5/24, Gateway not set → 10.0.0.1')
    expect(changeValue('networks[1]', null, 'bridge=vmbr1,tag=7')).toBe('added (Bridge vmbr1, VLAN 7)')
    expect(changeValue('networks[1]', 'bridge=vmbr1', null)).toBe('removed (Bridge vmbr1)')
    expect(changeValue('net0', 'bridge=vmbr0', 'bridge=vmbr0')).toBe('bridge=vmbr0 → bridge=vmbr0')  // nothing to explain: as it came
  })

  it('a disk or volume that is new', () => {
    expect(changeValue('disks[0].size_gb', null, 200)).toBe('added (200 GB)')
    expect(changeValue('container.volumes[/data].size_gb', 10, 20)).toBe('10 → 20 GB')
  })

  it('an SSH key by its comment and its end', () => {
    const key = (end: string, who: string) => `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample${end} ${who}`
    expect(changeValue('ssh_keys', [key('00000001', 'me@laptop')], [key('00000002', '')])).toBe('− me@laptop (ssh-ed25519 …00000001), + (ssh-ed25519 …00000002)')
  })

  it('a long text is compared line by line, so a change at its end is not cut off', () => {
    const text = 'x'.repeat(120)
    expect(partsOfChange('description', `${text}a`, `${text}b`)).toEqual([{ kind: 'text', from: `${text}a`, to: `${text}b` }])
    expect(partsOfChange('description', 'one\ntwo', 'one\n2')[0].kind).toBe('text')
  })
})

describe('secrets', () => {
  it('never shows the value of a field that is named like one', () => {
    const out = ['password', 'api_token', 'client_secret', 'private_key'].map((f) => changeValue(f, 'hunter2', 'hunter3'))
    expect(new Set(out)).toEqual(new Set(['hidden → hidden']))
    expect(changeValue('settings', { user: 'me', password: 'hunter2' }, { user: 'me', password: 'hunter3', port: 1 })).not.toContain('hunter')
    expect(changeValue('password', null, 'hunter2')).toBe('not set → hidden')
    expect(JSON.stringify(partsOfChange('password', 'a\nhunter2', 'b'))).not.toContain('hunter')
  })
  it('keeps the mask of the server', () => expect(changeValue('note', '***', 'x')).toBe('*** → x'))
})
