import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ApiError } from './api'
import { keepAsking, waitForRestart } from './reconnect'

let answer: () => Promise<Response>
const health = (instance: string) => async () => new Response(JSON.stringify({ ok: true, instance }))
const gone = async () => { throw new TypeError('Failed to fetch') }
beforeEach(() => { vi.useFakeTimers(); vi.stubGlobal('fetch', vi.fn(() => answer())) })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

it('waits until another process answers', async () => {
  const away = vi.fn(), done = vi.fn()
  answer = health('a')
  waitForRestart('a', { onAway: away }).then(done)
  await vi.advanceTimersByTimeAsync(3000)
  expect(done).not.toHaveBeenCalled()
  answer = gone
  await vi.advanceTimersByTimeAsync(2000)
  expect(away).toHaveBeenCalled()
  answer = health('b')
  await vi.advanceTimersByTimeAsync(1000)
  expect(done).toHaveBeenCalledWith(true)
})

it('gives up when nothing was restarted', async () => {
  const done = vi.fn()
  answer = health('a')
  waitForRestart('a', { maxMs: 5000 }).then(done)
  await vi.advanceTimersByTimeAsync(6000)
  expect(done).toHaveBeenCalledWith(false)
  const asked = vi.mocked(fetch).mock.calls.length
  await vi.advanceTimersByTimeAsync(5000)
  expect(vi.mocked(fetch).mock.calls.length).toBe(asked)
})

it('tells "no answer" from an error of Proxer, and an endless wait is no answer', async () => {
  const on = vi.fn(), bad = vi.fn()
  const answers: (() => Promise<string>)[] = [
    async () => 'one', async () => { throw new ApiError('bad gateway', 502) }, async () => { throw new ApiError('no', 403) }, () => new Promise(() => {})]
  const stop = keepAsking(() => (answers.shift() ?? (async () => 'end'))(), on, bad)
  await vi.advanceTimersByTimeAsync(4100)
  expect(on.mock.calls).toEqual([['one'], [null]])
  expect(bad).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(10_000)
  expect(on.mock.calls[2]).toEqual([null])
  stop()
})
