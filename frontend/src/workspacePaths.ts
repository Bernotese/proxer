/**
 * From a file of the workspace to the page that edits it, for the links of the pages History and Code.
 * null: no page edits this file (a module's template, AGENTS.md); the page Code shows it.
 */
export function editorOf(path: string): { href: string; label: string } | null {
  const one = (dir: string) => new RegExp(`^${dir}/([^/]+)\\.ya?ml$`).exec(path)?.[1]
  const enc = encodeURIComponent
  let id: string | undefined
  if ((id = one('vms'))) return { href: `#/vms/${enc(id)}`, label: `machine ${id}` }
  if ((id = one('hosts'))) return { href: `#/hosts/${enc(id)}`, label: `host ${id}` }
  if ((id = one('jobs'))) return { href: `#/jobs/def/${enc(id)}/edit`, label: `job ${id}` }
  if ((id = one('images'))) return { href: `#/images/${enc(id)}`, label: `image ${id}` }
  if ((id = one('apps'))) return { href: `#/apps/${enc(id)}`, label: `app ${id}` }
  if ((id = one('integrations'))) return { href: `#/integrations/${enc(id)}`, label: `connection ${id}` }
  if ((id = one('certificates'))) return { href: `#/certificates/${enc(id)}`, label: `certificate ${id}` }
  if ((id = one('subnets'))) return { href: `#/subnets/${enc(id)}`, label: `subnet ${id}` }
  if ((id = /^modules\/([^/]+)\//.exec(path)?.[1])) return { href: `#/modules/${enc(id)}`, label: `module ${id}` }
  if (path === 'baseline.yaml') return { href: '#/modules/~baseline', label: 'the baseline' }
  if (path === 'dashboard.yaml') return { href: '#/dashboard', label: 'the dashboard' }
  if (path === 'energy.yaml') return { href: '#/energy/devices', label: 'the energy settings' }
  if (path === 'proxer.yaml') return { href: '#/settings', label: 'the settings' }
  return null
}

/** The page Code at one file. */
export const codeHref = (path: string) => `#/code/${path.split('/').map(encodeURIComponent).join('/')}`
/** The history of one file: the commits that changed it. */
export const fileHistoryHref = (path: string) => `#/history/file/${path.split('/').map(encodeURIComponent).join('/')}`

/** The files an older version of which can be brought back from the history (history_api.py): one thing, one page. */
export const restorable = (path: string) => /^(vms|hosts|jobs)\/[^/]+\.yaml$/.test(path) || path === 'baseline.yaml'
