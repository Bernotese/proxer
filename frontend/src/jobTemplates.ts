import { CONNECTION, actionInfo, newStep } from './jobActions'
import data from './jobTemplates.json'
import { blocker } from './needs'
import type { Certificate, Feature, HostScope, IntegrationOut, JobDef, JobDefAction, JobDefOut, MachineRef, NotifyEvent, PipelineStep, Settings } from './types'

/**
 * The templates of "New job". The jobs are in jobTemplates.json, with the defaults of the backend left out, so that
 * backend/tests/test_job_templates.py can save each of them through the API. A pilot '' and a step without machines
 * are the user's to fill in: the backend refuses both.
 */
export type JobTemplate = {
  title: string; text: string
  /** the step it is about: another job that has it on a schedule is named */
  main: JobDefAction
  /** a channel with one of these events tells about it */
  told_by: NotifyEvent[]
  /** steps without machines get those that have this module */
  machines_with?: string
  job: {
    id: string; name: string; description: string; triggers: { schedules: string[] }
    stages: { name: string; steps: (Pick<PipelineStep, 'name' | 'action'> & { hosts?: Partial<HostScope>; options?: Record<string, unknown> })[] }[]
  }
}
export const JOB_TEMPLATES = data as JobTemplate[]

/** What is known about the workspace; undefined = not read yet, or not allowed to. */
export type Known = {
  machines?: MachineRef[]; connections?: IntegrationOut[]; jobs?: JobDefOut[]
  settings?: Settings; features?: Feature[] | null; certificates?: Pick<Certificate, 'id' | 'enabled'>[]
}

const noMachines = (h: HostScope) => !h.all && !h.names.length && !h.tags.length

/** The job of a template, fitted to the workspace: a free id, the machines it is about, no step for a connection that is not there. */
export function jobFrom(t: JobTemplate, known: Known = {}): JobDef {
  const uses = (m: MachineRef) => !!t.machines_with && !!m.modules?.some((id) => id.split('@')[0] === t.machines_with)
  const taken = (id: string) => known.jobs?.some((j) => j.job.id === id)
  let id = t.job.id
  for (let n = 2; taken(id); n++) id = `${t.job.id}-${n}`
  const there = (a: JobDefAction) => {
    const c = CONNECTION[a]
    // not known counts as not there: a step for every proxy must not slip in unseen
    return !c || !!known.connections?.some((i) => i.enabled && i.capabilities.includes(c.capability))
  }
  return {
    id, name: t.job.name, description: t.job.description, enabled: true,
    stages: t.job.stages.map((s) => ({
      name: s.name,
      steps: s.steps.filter((x) => there(x.action)).map((x) => {
        const step = { ...newStep(), ...x, options: { ...x.options }, hosts: { ...newStep().hosts, ...x.hosts } }
        return noMachines(step.hosts) ? { ...step, hosts: { ...step.hosts, names: (known.machines ?? []).filter(uses).map((m) => m.name) } } : step
      }),
    })).filter((s) => s.steps.length > 0),
    triggers: { schedules: [...t.job.triggers.schedules], api: false }, notify: { channels: [] }, params: {},
  }
}

/** `must`: the job cannot be saved before. Otherwise it can, but does not do all of it yet. */
export type OpenPoint = { text: string; must?: boolean; href?: string; action?: string; /** the job without what is asked for */ instead?: { label: string; job: JobDef } }

/** The function (GET /api/needs) whose requirements a step has. App updates need a place for backups and nothing else. */
const featureOf = (s: PipelineStep) => (s.action === 'vm-backup' ? (s.options.storage ? null : 'app_updates') : s.action === 'restore-test' ? 'restore_tests' : s.action === 'certificate' ? 'certificates' : null)

/** What is still missing for a job that came from a template, as the job is now. */
export function openPoints(t: JobTemplate, jd: JobDef, known: Known): OpenPoint[] {
  const out: OpenPoint[] = []
  const steps = jd.stages.flatMap((s) => s.steps)
  for (const s of steps) {
    if (s.action === 'upgrade' && s.options.pilot === '') {
      const { pilot: _p, health_timeout: _h, ...options } = s.options
      out.push({
        must: true, text: `Step “${s.name}”: name the pilot machine, the one whose failure hurts least.`,
        instead: { label: 'Update without a pilot', job: { ...jd, stages: jd.stages.map((x) => ({ ...x, steps: x.steps.map((y) => (y === s ? { ...y, options } : y)) })) } },
      })
    }
    if (s.action === 'configure' && noMachines(s.hosts)) {
      out.push({ must: true, text: `Step “${s.name}”: pick its machines${t.machines_with ? `, no machine has the module ${t.machines_with} yet` : ''}. Or remove the step.` })
    }
  }
  if (known.machines?.length === 0) out.push({ text: 'There is no machine yet, so there is nothing to do.', href: '#/machines', action: 'Open Machines' })
  else if (known.machines && steps.some((s) => s.action === 'vm-backup') && !known.machines.some((m) => m.on_proxmox)) {
    out.push({ text: 'No machine is on Proxmox yet. Until one is, the job succeeds without a backup and without a test.', href: '#/rollout', action: 'Open Rollout' })
  }
  if (known.certificates && steps.some((s) => s.action === 'certificate') && !known.certificates.some((c) => c.enabled)) {
    out.push({ text: 'There is no certificate yet that renews automatically.', href: '#/certificates', action: 'Open Certificates' })
  }
  for (const s of steps) {
    const n = blocker(known.features?.find((f) => f.id === featureOf(s)))
    if (n) out.push({ text: `Step “${s.name}” fails until this is there: ${n.text}${n.detail && ` (${n.detail})`}.${s.action === 'vm-backup' ? ' Or name a storage of Proxmox in the step.' : ''}`, href: n.href, action: n.action })
  }
  const hours = t.main === 'updates' ? known.settings?.updates_interval_hours : 0
  if (hours) out.push({ text: `Proxer already looks for updates every ${hours} hours by itself. One of the two is enough.`, href: '#/checks', action: 'Open Checks' })
  const same = known.jobs?.find((j) => j.job.enabled && j.job.triggers.schedules.length > 0 && j.job.stages.some((s) => s.steps.some((x) => x.action === t.main)))
  if (same) out.push({ text: `The job ${same.job.name || same.job.id} already has the step ${actionInfo(t.main)?.label} on a schedule.`, href: `#/jobs/def/${same.job.id}`, action: 'Open the job' })
  // a message of the job itself says how the run ended, not which updates there are; one for a success says nothing about a failure
  const own = t.main !== 'updates' && jd.notify.channels.some((c) => c.on.includes('failure') || c.on.includes('always'))
  if (known.settings && !own && !known.settings.notifications.some((c) => c.events.some((e) => t.told_by.includes(e)))) {
    out.push(known.settings.notifications.length === 0
      ? { text: 'Nobody gets a message yet: there is no notification channel.', href: '#/notifications', action: 'Add a channel' }
      : t.main === 'updates'
        ? { text: 'No notification channel tells about new updates: tick the event New updates on one.', href: '#/notifications', action: 'Open Notifications' }
        : { text: 'No notification channel tells when this goes wrong. Pick one below under Notifications.' })
  }
  return out
}
