import { describe, expect, it } from 'vitest'
import type { GitRemoteStatus } from '../types'
import { remoteState, remoteUnsaved, remoteUrlProblem } from './gitRemote'

const status = (s: Partial<GitRemoteStatus> = {}): GitRemoteStatus => ({
  configured: true, url: 'git@github.com:o/r.git', branch: 'main', host: 'github.com', public_key: 'ssh-ed25519 AAAA proxer-git-sync',
  host_keys: [], head: 'abc', pending: 0, syncing: false, last_sync: null, last_error: null, ...s,
})
const synced = { at: 1, commit: 'abc', url: 'git@github.com:o/r.git', branch: 'main' }

describe('remoteUrlProblem', () => {
  it.each(['', '  ', 'git@github.com:owner/repo.git', 'ssh://git@git.example:2222/owner/repo.git', 'forgejo@10.0.0.5:/srv/git/x.git', 'git@[fd00::1]:o/r.git'])(
    'accepts %j', (url) => expect(remoteUrlProblem(url)).toBeNull())
  it.each(['/srv/repo.git', 'ext::sh -c id', '-oProxyCommand=id', 'git@host:re po.git', 'host:repo.git', 'file:///x'])(
    'refuses %j', (url) => expect(remoteUrlProblem(url)).toMatch(/SSH address/))
  it('says what to use instead of HTTPS', () => expect(remoteUrlProblem('https://github.com/o/r.git')).toMatch(/not the HTTPS one/))
})

describe('remoteState', () => {
  it('is off without a remote', () => expect(remoteState(status({ configured: false, url: null, pending: null }))).toEqual({ tone: 'off', label: 'not set up' }))
  it('is busy while a push runs', () => expect(remoteState(status({ syncing: true, last_error: { at: 1, kind: 'auth', message: 'x' } })).tone).toBe('busy'))
  it('shows a failure before the count', () => expect(remoteState(status({ pending: 2, last_error: { at: 1, kind: 'rejected', message: 'x' } }))).toEqual({ tone: 'bad', label: 'last push failed' }))
  it('counts what is not pushed', () => {
    expect(remoteState(status({ pending: 1, last_sync: synced })).label).toBe('1 commit not pushed yet')
    expect(remoteState(status({ pending: 3 })).label).toBe('3 commits not pushed yet')
  })
  it('is in sync after a push with nothing left', () => expect(remoteState(status({ last_sync: synced }))).toEqual({ tone: 'ok', label: 'in sync' }))
})

describe('remoteUnsaved', () => {
  it('compares the form with the saved address', () => {
    expect(remoteUnsaved({ url: 'git@github.com:o/r.git', branch: 'main' }, status())).toBe(false)
    expect(remoteUnsaved({ url: ' git@github.com:o/r.git ', branch: '' }, status())).toBe(false)
    expect(remoteUnsaved({ url: 'git@github.com:o/other.git', branch: 'main' }, status())).toBe(true)
    expect(remoteUnsaved({ url: null, branch: 'main' }, status({ configured: false, url: null }))).toBe(false)
  })
})
