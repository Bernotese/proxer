import { useEffect, useState } from 'react'
import { onAnswer, onWrite } from './answers'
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
