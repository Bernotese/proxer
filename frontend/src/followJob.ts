import { api, ApiError } from './api'
import type { Job } from './types'

/** The pause between two questions while the run is in progress, and the first pause after a failed question. */
export const POLL_MS = 2000
/** The longest pause between two questions while the connection is lost. */
export const MAX_WAIT_MS = 30000

type Handlers = {
  /** The run ended (succeeded, failed or cancelled). Nothing is asked after this. */
  onEnd: (job: Job) => void
  /** true: a question failed and is asked again with a growing pause; false: an answer came again. */
  onLost: (lost: boolean) => void
  /** The server no longer knows the run (404). Nothing is asked after this. */
  onGone: (message: string) => void
}

/**
 * Asks for a run until it ends. A question that fails (no network, a 5xx while the service restarts) says
 * nothing about the run: it is asked again, with a pause that doubles up to MAX_WAIT_MS and starts over with
 * the next answer. One question at a time: the next pause begins when the answer is there. The returned
 * function stops it and clears the timer; no handler is called after that.
 */
export function followJob(id: string, on: Handlers): () => void {
  let stop = false
  let timer: number | undefined
  let lost = false
  const later = (wait: number, next: number) => { timer = window.setTimeout(() => ask(next), wait) }
  const ask = (wait: number) => {
    api.job(id).then((j) => {
      if (stop) return
      if (lost) { lost = false; on.onLost(false) }
      if (j.status === 'queued' || j.status === 'running') later(POLL_MS, POLL_MS)
      else on.onEnd(j)
    }).catch((e) => {
      if (stop) return
      if (e instanceof ApiError && e.status === 404) { on.onGone(e.message); return }
      if (!lost) { lost = true; on.onLost(true) }
      later(wait, Math.min(wait * 2, MAX_WAIT_MS))
    })
  }
  later(POLL_MS, POLL_MS)
  return () => { stop = true; window.clearTimeout(timer) }
}

/** Waits for a run and rejects when it did not succeed. For a page that goes on with something after it. */
export const jobEnd = (id: string) => new Promise<void>((resolve, reject) => {
  followJob(id, {
    onLost: () => {},
    onEnd: (j) => (j.status === 'succeeded' ? resolve() : reject(new Error(`The run ${j.status === 'cancelled' ? 'was cancelled' : 'failed'}. [run ${j.id}]`))),
    onGone: () => reject(new Error(`The run is no longer in the list, its result is unknown. [run ${id}]`)),
  })
})
