import { api } from './api'
import type { PipelineStep } from './types'

/**
 * Change the options of one step of a saved job (`options` null: remove the step). The server changes this step alone, and
 * only while it is still the one that was read here. A stage without steps goes, and so does a job without stages.
 */
export async function changeStep(job: string, is: (s: PipelineStep) => boolean, options: Record<string, unknown> | null): Promise<void> {
  const step = (await api.jobDef(job)).job.stages.flatMap((s) => s.steps).find(is)
  if (!step) throw new Error(`The job ${job} was changed meanwhile and does not have this step any more. Reload the page.`)
  await api.changeJobStep(job, step, options)
}
