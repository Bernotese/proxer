import { useEffect, useRef, useState } from 'react'
import { onAnswer, onWrite, seen } from './answers'
import { api } from './api'
import { isGoing } from './pages/runList'
import type { Job } from './types'

const IDLE_MS = 15000, GOING_MS = 5000

/** The runs that are going or waiting, for the side bar. It takes every answer of the list of runs, whoever asked for it (the pages Runs and
 *  Overview ask often), and asks itself only when none came for a while, sooner while there is a run, and after every write: that may have started one. */
export function useActiveRuns(): Job[] {
  const [runs, setRuns] = useState<Job[]>([])
  useEffect(() => {
    let timer: number | undefined
    let last: Job[] = [], active = last
    const plan = () => { window.clearTimeout(timer); timer = window.setTimeout(ask, active.length ? GOING_MS : IDLE_MS) }
    const ask = () => { plan(); if (!document.hidden) api.jobs().catch(() => {}) }
    const offAnswer = onAnswer<Job[]>('/api/jobs', (all) => {
      if (all !== last) { last = all; active = all.filter(isGoing); setRuns(active) }  // the same answer: nothing to draw
      plan()
    })
    const offWrite = onWrite(ask)
    ask()
    return () => { offAnswer(); offWrite(); window.clearTimeout(timer) }
  }, [])
  return runs
}

/** Calls `f` when a run of one of these actions has ended, whoever started it: a page that shows what such a run finds loads it again.
 *  It asks for nothing itself, the side bar does (above), and not while the tab is hidden. */
export function useRunEnded(actions: readonly string[], f: () => void) {
  const latest = useRef(f)
  useEffect(() => { latest.current = f })
  const which = actions.join()
  useEffect(() => {
    const ended = (all: Job[]) => new Set(all.filter((j) => !isGoing(j) && which.split(',').includes(j.action)).map((j) => j.id))
    const start = seen<Job[]>('/api/jobs')
    let known = start && ended(start)
    return onAnswer<Job[]>('/api/jobs', (all) => {
      const now = ended(all), before = known
      known = now
      if (before && [...now].some((id) => !before.has(id))) latest.current()
    })
  }, [which])
}
