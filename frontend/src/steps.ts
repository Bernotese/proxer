import { api } from './api'
import type { PipelineStep } from './types'

/**
 * Change the options of one step of a saved job (`options` null: remove the step). The job is read again, so that
 * nothing somebody else changed in it is lost. A stage without steps goes, and so does a job without stages.
 */
export async function changeStep(job: string, is: (s: PipelineStep) => boolean, options: Record<string, unknown> | null): Promise<void> {
  const { job: jd } = await api.jobDef(job)
  const step = jd.stages.flatMap((s) => s.steps).find(is)
  if (!step) throw new Error(`The job ${job} was changed meanwhile and does not have this step any more. Reload the page.`)
  const stages = jd.stages
    .map((s) => ({ ...s, steps: s.steps.flatMap((x) => (x !== step ? [x] : options ? [{ ...x, options }] : [])) }))
    .filter((s) => s.steps.length > 0)
  if (stages.length === 0) await api.deleteJobDef(job)
  else await api.saveJobDef({ ...jd, stages })
}
