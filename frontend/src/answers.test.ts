import { beforeEach, describe, expect, it, vi } from 'vitest'

let api: typeof import('./api').api
let seen: typeof import('./answers').seen
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>()
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 })

beforeEach(async () => {
  vi.resetModules()
  api = (await import('./api')).api
  seen = (await import('./answers')).seen
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

describe('the last answers', () => {
  it('are there for the next page, and the same object while nothing changed', async () => {
    expect(seen('/api/vms')).toBeNull()
    fetchMock.mockImplementation(async () => json([{ name: 'web01' }]))
    const first = await api.vms()
    expect(seen('/api/vms')).toBe(first)
    expect(await api.vms()).toBe(first)
    fetchMock.mockImplementation(async () => json([{ name: 'web02' }]))
    expect(await api.vms()).toEqual([{ name: 'web02' }])
    expect(seen('/api/vms')).toEqual([{ name: 'web02' }])
  })

  it('share one request while it is on its way', async () => {
    fetchMock.mockImplementation(async () => json([]))
    await Promise.all([api.vms(), api.vms(), api.jobs()])
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('are forgotten with a write, also one that was asked for before it', async () => {
    fetchMock.mockImplementation(async () => json([{ name: 'web01' }]))
    await api.vms()
    let old!: (r: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise((r) => { old = r }))
    const before = api.vms()
    await api.deleteVm('web01')
    expect(seen('/api/vms')).toBeNull()
    fetchMock.mockImplementation(async () => json([]))
    const after = api.vms()  // asks again instead of joining the old request
    old(json([{ name: 'web01' }]))
    await before
    expect(await after).toEqual([])
    expect(seen('/api/vms')).toEqual([])
  })

  it('stay over a calculation, but not over the save of a machine called preview', async () => {
    fetchMock.mockImplementation(async () => json([]))
    await api.vms()
    await api.cronPreview('0 3 * * *')
    expect(seen('/api/vms')).toEqual([])
    await api.deleteVm('preview')
    expect(seen('/api/vms')).toBeNull()
  })

  it('never hold anything but the lists', async () => {
    fetchMock.mockImplementation(async () => json({ name: 'x', value: 'geheim' }))
    await api.settings()
    expect(seen('/api/settings')).toBeNull()
  })
})
