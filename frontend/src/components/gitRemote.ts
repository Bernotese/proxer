import type { GitRemote, GitRemoteStatus } from '../types'
import type { Tone } from './ui'

const SSH_URL = /^ssh:\/\/([A-Za-z0-9_][A-Za-z0-9._-]*@)?([A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?\/[A-Za-z0-9._~][A-Za-z0-9._~/-]*$/
const SCP_URL = /^[A-Za-z0-9_][A-Za-z0-9._-]*@([A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:]+\]):\/?[A-Za-z0-9._~][A-Za-z0-9._~/-]*$/

/** A hint while typing; the API has the last word. null = fine (or empty = off). */
export function remoteUrlProblem(url: string | null | undefined): string | null {
  const v = (url ?? '').trim()
  if (!v) return null
  if (/^https?:\/\//i.test(v)) return 'Use the SSH address of the repository (git@host:owner/repo.git), not the HTTPS one.'
  if (!SSH_URL.test(v) && !SCP_URL.test(v)) return 'An SSH address like git@github.com:owner/repo.git or ssh://git@git.example:2222/owner/repo.git.'
  return null
}

/** The one lamp and line of the card: where the mirror stands. */
export function remoteState(st: GitRemoteStatus): { tone: Tone; label: string } {
  if (!st.configured) return { tone: 'off', label: 'not set up' }
  if (st.syncing) return { tone: 'busy', label: 'pushing…' }
  if (st.last_error) return { tone: 'bad', label: 'last push failed' }
  if (st.pending) return { tone: 'warn', label: `${st.pending} commit${st.pending === 1 ? '' : 's'} not pushed yet` }
  if (st.last_sync) return { tone: 'ok', label: 'in sync' }
  return { tone: 'warn', label: 'not pushed yet' }
}

/** The form differs from what is saved: the actions below still use the saved address. */
export function remoteUnsaved(form: GitRemote, st: GitRemoteStatus): boolean {
  return (form.url ?? '').trim() !== (st.url ?? '') || ((form.branch ?? '').trim() || 'main') !== st.branch
}
