import { describe, expect, it } from 'vitest'
import type { UpdateStatus } from '../types'
import { followsText, headline, updateRows } from './updateCheck'

const GIB = 1024 ** 3
const base: UpdateStatus = {
  installed: { version: '0.12.0', commit: '9020b8d00000' },
  source: { kind: 'git', repo: 'https://github.com/Bernotese/proxer.git' },
  follows: { kind: 'latest', value: null },
  remote: { checked: true, ok: true, at: '2026-12-20T12:00:00+00:00', error: null, latest: '0.13.0', possible: true },
  target: { version: '0.13.0', state: 'update', detail: 'Newer than the installed Proxer 0.12.0.' },
  changes: { available: true, releases: [], compare_url: null, reason: '', breaking: { state: 'none', items: [], unread: [], mark: '' } },
  disk: { available: true, volumes: [{ paths: ['/opt/proxer', '/var/lib/proxer'], uses: ['Program and build', 'Data and workspace'], free: 6 * GIB, total: 8 * GIB, low: false }], needed: GIB, basis: 'about 1 GiB for the build', reason: '' },
  rollback: { available: true, points: [{ name: '20261220-122006-v0.11.2', version: '0.11.2', created: '2026-12-20T12:20:06+01:00', size: 200 * 1024 ** 2 }, { name: '20261217-101500-v0.10.1', version: '0.10.1', created: '2026-12-17T10:15:00+01:00', size: null }], reason: '' },
  host: { available: false, reason: 'The snapshot of the container belongs to the Proxmox host.' },
  procedure: { steps: [], docs: '' }, start: { possible: true, blockers: [] },
}
const row = (s: UpdateStatus, id: string) => updateRows(s).find((r) => r.id === id)!

describe('update check', () => {
  it('shows an available update with the installed and the chosen version', () => {
    expect(headline(base)).toEqual({ tone: 'warn', text: 'Update available: Proxer 0.13.0' })
    expect(row(base, 'installed')).toMatchObject({ value: 'Proxer 0.12.0 (commit 9020b8d)', hint: 'from https://github.com/Bernotese/proxer.git' })
    expect(row(base, 'target')).toMatchObject({ value: 'Proxer 0.13.0', tone: 'warn' })
    expect(row(base, 'target').hint).toContain('Follows: the latest release.')
  })

  it('is calm when the installed version is the current one', () => {
    const s: UpdateStatus = { ...base, target: { version: '0.12.0', state: 'current', detail: 'Proxer 0.12.0 is installed.' } }
    expect(headline(s)).toEqual({ tone: 'ok', text: 'Proxer 0.12.0 is up to date' })
    expect(row(s, 'target').tone).toBe('ok')
  })

  it('says that the releases could not be read, and guesses no version', () => {
    const s: UpdateStatus = {
      ...base, remote: { ...base.remote, ok: false, latest: null, error: 'The releases could not be read.' },
      target: { version: null, state: 'unknown', detail: 'The releases could not be read.' },
    }
    expect(headline(s).text).toBe('The releases could not be read (offline?)')
    expect(row(s, 'target')).toMatchObject({ value: 'not available', tone: 'warn' })
    expect(headline({ ...s, remote: { ...s.remote, checked: false, error: null } }).text).toBe('Not checked yet')
  })

  it('names a local source checkout, a pinned release and a branch', () => {
    const local: UpdateStatus = {
      ...base, source: { kind: 'local', repo: null }, follows: { kind: 'unknown', value: null },
      remote: { ...base.remote, checked: false, ok: false, possible: false, latest: null },
      target: { version: null, state: 'local', detail: 'Installed from a local source checkout.' },
    }
    expect(headline(local)).toEqual({ tone: 'none', text: 'Installed from a local source checkout' })
    expect(row(local, 'installed').hint).toBe('from a local source checkout')
    expect(row(local, 'target').value).toBe('the checkout you pass to proxer.sh')
    expect(row(local, 'target').hint).not.toContain('Follows')
    expect(followsText({ ...base, follows: { kind: 'release', value: '0.12.0' } })).toBe('release 0.12.0 (pinned)')
    const branch: UpdateStatus = { ...base, follows: { kind: 'branch', value: 'main' }, target: { version: null, state: 'branch', detail: '' } }
    expect(row(branch, 'target').value).toBe('the newest commit of main')
  })

  it('warns about little disk space and names what is on the volume', () => {
    expect(row(base, 'disk-0')).toMatchObject({ tone: 'ok', value: '6.0 GB free of 8.0 GB' })
    const low: UpdateStatus = { ...base, disk: { ...base.disk, volumes: [{ ...base.disk.volumes[0], free: GIB / 2, low: true }] } }
    expect(row(low, 'disk-0').tone).toBe('bad')
    expect(row(low, 'disk-0').hint).toContain('Less than 1.0 GB')
    expect(row({ ...base, disk: { ...base.disk, available: false, volumes: [], reason: 'The free space could not be read.' } }, 'disk'))
      .toMatchObject({ value: 'not available', tone: 'none', hint: 'The free space could not be read.' })
  })

  it('marks what it cannot know as not available, with the reason', () => {
    expect(row(base, 'host')).toMatchObject({ value: 'not available', tone: 'none', hint: base.host.reason })
    expect(row(base, 'rollback').value).toContain('Proxer 0.11.2, saved ')
    expect(row(base, 'rollback').value).toContain('200 MB')
    expect(row(base, 'rollback').hint).toContain('20261220-122006-v0.11.2 (and 1 older)')
    const hidden: UpdateStatus = { ...base, rollback: { available: false, points: [], reason: 'only root reads them' } }
    expect(row(hidden, 'rollback')).toMatchObject({ value: 'not available', tone: 'none', hint: 'only root reads them' })
    expect(row({ ...base, rollback: { available: true, points: [], reason: '' } }, 'rollback').value).toBe('none yet')
  })
})
