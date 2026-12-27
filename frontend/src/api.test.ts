import { beforeEach, describe, expect, it, vi } from 'vitest'

// The session gate is module state, so every test gets a fresh copy of the module.
let mod: typeof import('./api')
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>()
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const expired = () => json({ detail: 'login required' }, 401)
const requests = () => fetchMock.mock.calls.map(([url, init]) => `${init?.method} ${url}`)
/** Let every promise that can settle do so. */
const flush = () => new Promise((r) => setTimeout(r, 0))
const failure = (p: Promise<unknown>) => p.then(() => { throw new Error('should have failed') }, (e) => e as InstanceType<typeof mod.ApiError>)

beforeEach(async () => {
  vi.resetModules()
  mod = await import('./api')
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

/** Counts the "session expired" events from now on. */
function countExpired() {
  const seen = vi.fn()
  window.addEventListener(mod.UNAUTHORIZED, seen)
  return seen
}

describe('session expiry', () => {
  it('holds a GET that got a 401 and sends it again after the login', async () => {
    const seen = countExpired()
    fetchMock.mockResolvedValueOnce(expired())
    const settled = vi.fn()
    const result = mod.api.vms()
    result.then(settled, settled)
    await flush()
    expect(seen).toHaveBeenCalledTimes(1)
    expect(settled).not.toHaveBeenCalled()

    fetchMock.mockResolvedValueOnce(json([{ name: 'web01' }]))
    mod.sessionRestored()
    await expect(result).resolves.toEqual([{ name: 'web01' }])
    expect(requests()).toEqual(['GET /api/vms', 'GET /api/vms'])
  })

  it('sends nothing for a GET while the session is over, and one request per URL afterwards', async () => {
    const seen = countExpired()
    fetchMock.mockResolvedValueOnce(expired())
    const polls = [mod.api.vms()]
    await flush()
    polls.push(mod.api.vms(), mod.api.vms())
    const other = mod.api.modules()
    await flush()
    expect(requests()).toEqual(['GET /api/vms'])

    fetchMock.mockImplementation(async (url) => json([url]))
    mod.sessionRestored()
    expect(await Promise.all(polls)).toEqual([['/api/vms'], ['/api/vms'], ['/api/vms']])
    expect(await other).toEqual(['/api/modules'])
    expect(requests().slice(1).sort()).toEqual(['GET /api/modules', 'GET /api/vms'])
    expect(seen).toHaveBeenCalledTimes(1)
  })

  it('announces the expiry once when several requests are refused together', async () => {
    const seen = countExpired()
    fetchMock.mockImplementation(async () => expired())
    void mod.api.vms()
    void mod.api.modules()
    await flush()
    expect(seen).toHaveBeenCalledTimes(1)
  })

  it('fails a write with the session message and never repeats it', async () => {
    const seen = countExpired()
    fetchMock.mockResolvedValueOnce(expired())
    const err = await failure(mod.api.deleteModule('nginx'))
    expect(err).toBeInstanceOf(mod.ApiError)
    expect(err.status).toBe(401)
    expect(err.message).toBe(mod.SESSION_EXPIRED)
    expect(seen).toHaveBeenCalledTimes(1)

    mod.sessionRestored()
    await flush()
    expect(requests()).toEqual(['DELETE /api/modules/nginx'])
  })

  it('a wrong password is an ordinary error, not an expired session', async () => {
    const seen = countExpired()
    fetchMock.mockResolvedValueOnce(json({ detail: 'wrong user name or password' }, 401))
    const err = await failure(mod.api.login('admin', 'x'))
    expect(err.message).toBe('wrong user name or password')
    expect(seen).not.toHaveBeenCalled()
  })

  it('lets the login and the status check through while other requests wait', async () => {
    fetchMock.mockResolvedValueOnce(expired())
    void mod.api.vms()
    await flush()
    fetchMock.mockImplementation(async () => json({ ok: true, user: 'admin' }))
    await mod.api.login('admin', 'secret')
    await mod.api.authStatus()
    expect(requests()).toEqual(['GET /api/vms', 'POST /api/auth/login', 'GET /api/auth/status'])
  })

  it('asks again when the new session ends too, without losing the waiting request', async () => {
    const seen = countExpired()
    fetchMock.mockResolvedValueOnce(expired()).mockResolvedValueOnce(expired())
    const result = mod.api.vms()
    await flush()
    mod.sessionRestored()
    await flush()
    expect(seen).toHaveBeenCalledTimes(2)

    fetchMock.mockResolvedValueOnce(json([]))
    mod.sessionRestored()
    await expect(result).resolves.toEqual([])
  })
})

describe('API errors', () => {
  const messageFor = async (res: Response) => {
    fetchMock.mockResolvedValueOnce(res)
    return failure(mod.api.vms())
  }

  it('shows the detail of the API, or the status when the answer is not JSON', async () => {
    expect((await messageFor(json({ detail: 'no such VM' }, 404))).message).toBe('no such VM')
    const err = await messageFor(new Response('<html>', { status: 502, statusText: 'Bad Gateway' }))
    expect(err.message).toBe('502 Bad Gateway')
    expect(err.status).toBe(502)
  })

  it('names the field of a validation error', async () => {
    const detail = [{ loc: ['body', 'disk', 'size'], msg: 'too small' }, { loc: ['body', 'name'], msg: 'required' }]
    expect((await messageFor(json({ detail }, 422))).message).toBe('disk.size: too small; name: required')
  })

  it('explains a missing role', async () => {
    const detail = "your role 'viewer' may only read"
    expect((await messageFor(json({ detail }, 403))).message).toBe(`Your role (viewer) may not do this. (${detail})`)
  })

  it('links the run that is in the way', async () => {
    const job = { id: 'abc123', action: 'deploy', target: 'web01' }
    const err = await messageFor(json({ detail: 'busy', job }, 409))
    expect(err.job).toEqual(job)
    expect(err.message).toContain('Another run is still going: Roll out web01.')
    expect(err.message).toContain('[run abc123]')
  })
})

describe('the commit of a save', () => {
  const answer = (commit?: string) => new Response('{}', { status: 200, headers: commit ? { 'X-Proxer-Commit': commit } : undefined })

  it('is taken from the X-Proxer-Commit header of the answer', async () => {
    const { lastSave } = await import('./saveState')  // the copy the fresh API module uses
    expect(lastSave()).toBeNull()
    for (const [header, want] of [
      ['abc1234', { commit: 'abc1234', pending: false }],
      ['pending', { commit: null, pending: true }],
      ['unchanged', { commit: null, pending: false }],
    ] as const) {
      fetchMock.mockResolvedValueOnce(answer(header))
      await mod.api.saveVm({ name: 'web01' } as never)
      expect(lastSave()).toEqual(want)
    }
  })

  it('stays as it is after an answer without the header, and after a save that failed', async () => {
    const { lastSave } = await import('./saveState')
    fetchMock.mockResolvedValueOnce(answer('pending'))
    await mod.api.saveVm({ name: 'web01' } as never)
    fetchMock.mockResolvedValueOnce(answer())
    await mod.api.vms()
    fetchMock.mockResolvedValueOnce(json({ detail: 'no' }, 422))
    await failure(mod.api.saveVm({ name: 'web01' } as never))
    expect(lastSave()).toEqual({ commit: null, pending: true })
  })
})

describe('hub calls', () => {
  it('carries what still uses a module when the hub refuses to remove it', async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: 'module docker is still in use', used_by: ['vm:web-01', 'baseline'] }, 409))
    const err = await failure(mod.api.hubRemove('docker'))
    expect(requests()).toEqual(['DELETE /api/hub/modules/docker'])
    expect(err.message).toBe('module docker is still in use')
    expect(err.usedBy).toEqual(['vm:web-01', 'baseline'])
  })

  it('sends an archive as a form, so the browser writes the multipart header', async () => {
    fetchMock.mockResolvedValueOnce(json({ installed: [{ id: 'motd', version: '1.0.0' }], commit: 'abc' }))
    const file = new File(['x'], 'motd-1.0.0.tar.gz')
    await mod.api.hubUpload(file, true)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/hub/upload?replace=true')
    expect(init?.headers).toBeUndefined()
    expect(init?.body).toBeInstanceOf(FormData)
    expect((init!.body as FormData).get('file')).toBeInstanceOf(File)
  })

  it('asks for the preview of a version and names version and mode in an update', async () => {
    fetchMock.mockImplementation(async () => json({}))
    await mod.api.hubModule('docker')
    await mod.api.hubModule('docker', '1.0.0')
    await mod.api.hubUpdate('nginx', { version: '1.2.0', mode: 'keep' })
    await mod.api.hubInstallSet('base')
    await mod.api.hubInstallSet('base', { baseline: true })
    await mod.api.hubAddImage('debian-13')
    await mod.api.hubAddImage('debian-13', true)
    expect(requests()).toEqual(['GET /api/hub/modules/docker', 'GET /api/hub/modules/docker?version=1.0.0',
      'POST /api/hub/modules/nginx/update', 'POST /api/hub/sets/base/install', 'POST /api/hub/sets/base/install',
      'POST /api/hub/images/debian-13/add', 'POST /api/hub/images/debian-13/add'])
    const bodies = fetchMock.mock.calls.map(([, init]) => init?.body)
    expect(bodies.slice(2)).toEqual(['{"version":"1.2.0","mode":"keep"}', '{"images":false,"baseline":false}',
      '{"images":false,"baseline":true}', '{}', '{"default":true}'])
  })
})

describe('starting a run', () => {
  it('is one start for a double press, and a new one after the answer', async () => {
    fetchMock.mockImplementation(async () => json({ id: 'j1' }))
    const [a, b] = await Promise.all([mod.api.runJobDef('nightly'), mod.api.runJobDef('nightly')])
    expect(a).toBe(b)
    expect(requests()).toEqual(['POST /api/job-defs/nightly/run'])
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]!.body))).toEqual({ params: {}, queue: true })
    await Promise.all([mod.api.runJobDef('nightly'), mod.api.startJob('plan'), mod.api.startJob('drift')])
    expect(requests().length).toBe(4)
    fetchMock.mockImplementation(async () => json({ detail: 'busy' }, 409))
    await expect(mod.api.startJob('plan')).rejects.toThrow('busy')
    await expect(mod.api.startJob('plan')).rejects.toThrow('busy')
    expect(requests().length).toBe(6)
  })
})
