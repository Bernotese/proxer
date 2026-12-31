import { api } from './api'
import { machineHref } from './machines'
import type { Usage, UsageKind, UsageRef } from './types'

/** Where a reference leads: every kind has a page of its own or the list it is in. */
export function usageHref({ kind, id }: Pick<UsageRef, 'kind' | 'id'>): string {
  const name = encodeURIComponent(id)
  switch (kind) {
    case 'vm': case 'host': return machineHref(id, kind)
    case 'baseline': return '#/modules/~baseline'
    case 'module': return `#/modules/${name}`
    case 'job': return `#/jobs/def/${name}`
    case 'app': return `#/apps/${name}`
    case 'image': return '#/images'
    case 'certificate': return '#/certificates'
    case 'integration': return `#/integrations/${name}`
    case 'energy': return '#/energy/devices'
    case 'documentation': return '#/documentation'
    case 'secret': return `#/secrets/${id.split('/').map(encodeURIComponent).join('/')}`
  }
}

const LABEL: Record<UsageRef['kind'], string> = {
  vm: 'machine', host: 'machine', baseline: '', module: 'module', job: 'job', app: 'app', image: 'image', certificate: 'certificate', integration: 'connection', secret: 'secret', documentation: '', energy: '',
}
export const usageLabel = ({ kind, id }: Pick<UsageRef, 'kind' | 'id'>) => `${LABEL[kind]} ${id}`.trim()

/** For the question before something is removed: what still refers to it, as its own paragraph. Empty when
 * nothing does, or when it cannot be found out (the removal itself does not depend on it). */
export async function usageQuestion(kind: UsageKind, id: string): Promise<string> {
  let usage: Usage
  try { usage = await api.usage(kind, id) } catch { return '' }
  if (!usage.used_by.length) return ''
  return `\n\nStill used by:\n${usage.used_by.map((r) => `- ${usageLabel(r)}${r.how.length ? ` (${r.how.join(', ')})` : ''}`).join('\n')}`
}
