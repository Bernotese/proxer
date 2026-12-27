import { ApiError } from './api'

/**
 * For whatever stops the Proxer service while its page stays open (a restart, an update): ask again and again, live
 * with no answer for a while, and notice for certain that another process answers.
 */

/** No answer from Proxer itself: the connection failed, it took too long, or a reverse proxy has nobody behind it. */
export const isAway = (e: unknown) => !(e instanceof ApiError) || [502, 503, 504].includes(e.status)

const inTime = <T>(work: Promise<T>, ms: number) => new Promise<T>((resolve, reject) => {
  const timer = window.setTimeout(() => reject(new Error('no answer')), ms)
  work.then(resolve, reject).finally(() => window.clearTimeout(timer))
})

/**
 * Calls `ask` now and then every `everyMs`, never twice at once. `on` gets each answer, or null while Proxer is away;
 * an error that Proxer itself gives goes to `onError`. Returns the function that ends it.
 */
export function keepAsking<T>(ask: () => Promise<T>, on: (answer: T | null) => void, onError: (e: Error) => void = () => {}, { everyMs = 2000, timeoutMs = 8000 } = {}): () => void {
  let stopped = false, timer: number | undefined
  const turn = async () => {
    try {
      const answer = await inTime(ask(), timeoutMs)
      if (!stopped) on(answer)
    } catch (e) {
      if (!stopped) { if (isAway(e)) on(null); else onError(e as Error) }
    }
    if (!stopped) timer = window.setTimeout(turn, everyMs)
  }
  turn()
  return () => { stopped = true; window.clearTimeout(timer) }
}

/** Which process answers: another value means that Proxer was started again. Needs no session. */
export async function instance(): Promise<string> {
  const r = await fetch('/api/health', { cache: 'no-store' })
  if (!r.ok) throw new Error(`${r.status}`)
  return String((await r.json()).instance ?? '')
}

/**
 * Waits until another process than `before` (from instance(), asked before the restart) answers. `onAway` is called
 * when Proxer stops answering. Resolves with false when that has not happened after `maxMs`.
 */
export function waitForRestart(before: string, { maxMs = 120_000, everyMs = 1000, onAway }: { maxMs?: number; everyMs?: number; onAway?: () => void } = {}): Promise<boolean> {
  return new Promise((resolve) => {
    const end = (ok: boolean) => { stop(); window.clearTimeout(limit); resolve(ok) }
    const limit = window.setTimeout(() => end(false), maxMs)
    const stop = keepAsking(instance, (now) => { if (now === null) onAway?.(); else if (now !== before) end(true) }, undefined, { everyMs })
  })
}
