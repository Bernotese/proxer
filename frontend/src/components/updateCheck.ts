import type { UpdateStatus } from '../types'
import { fmtBytes } from './LiveStatus'
import { stamp } from '../time'

/** One line of the update check: a lamp, what it is about, what is known, and a remark. */
export type UpdateRow = { id: string; label: string; tone: 'ok' | 'warn' | 'bad' | 'none'; value: string; hint?: string }

const NOT_AVAILABLE = 'not available'

const day = (iso: string | null) => {
  const d = iso ? new Date(iso) : null
  return d && !Number.isNaN(d.getTime()) ? stamp(d) : (iso ?? '')
}

export function followsText(s: UpdateStatus): string {
  if (s.source.kind === 'local') return 'a local source checkout'
  if (s.follows.kind === 'latest') return 'the latest release'
  if (s.follows.kind === 'release') return `release ${s.follows.value} (pinned)`
  if (s.follows.kind === 'branch') return `the branch ${s.follows.value} (development)`
  return NOT_AVAILABLE
}

export function headline(s: UpdateStatus): { tone: UpdateRow['tone']; text: string } {
  switch (s.target.state) {
    case 'update': return { tone: 'warn', text: `Update available: Proxer ${s.target.version}` }
    case 'current': return { tone: 'ok', text: `Proxer ${s.installed.version} is up to date` }
    case 'newer_installed': return { tone: 'warn', text: `Proxer ${s.installed.version} is newer than ${s.target.version}` }
    case 'local': return { tone: 'none', text: 'Installed from a local source checkout' }
    case 'branch': return { tone: 'none', text: `Follows the branch ${s.follows.value}` }
    default:
      if (s.remote.checked && !s.remote.ok) return { tone: 'warn', text: 'The releases could not be read (offline?)' }
      return { tone: 'none', text: s.remote.possible ? 'Not checked yet' : 'No release to compare with' }
  }
}

/** What the card lists. Whatever the server could not read says "not available" and why, never a guess. */
export function updateRows(s: UpdateStatus): UpdateRow[] {
  const rows: UpdateRow[] = []
  const from = s.source.kind === 'git' ? (s.source.repo ?? 'a git repository')
    : s.source.kind === 'local' ? 'a local source checkout' : null
  rows.push({
    id: 'installed', label: 'Installed', tone: 'ok',
    value: `Proxer ${s.installed.version}${s.installed.commit ? ` (commit ${s.installed.commit.slice(0, 7)})` : ''}`,
    hint: from ? `from ${from}` : 'How it was installed is not known (not by the installer).',
  })
  const head = headline(s)
  rows.push({
    id: 'target', label: 'An update installs', tone: head.tone,
    value: s.target.version ? `Proxer ${s.target.version}` : s.target.state === 'branch' ? `the newest commit of ${s.follows.value}`
      : s.target.state === 'local' ? 'the checkout you pass to proxer.sh' : NOT_AVAILABLE,
    hint: `${s.target.detail}${s.source.kind === 'git' ? ` Follows: ${followsText(s)}.` : ''}`,
  })
  if (!s.disk.available) {
    rows.push({ id: 'disk', label: 'Free disk space', tone: 'none', value: NOT_AVAILABLE, hint: s.disk.reason })
  } else {
    s.disk.volumes.forEach((v, i) => rows.push({
      id: `disk-${i}`, label: 'Free disk space', tone: v.low ? 'bad' : 'ok',
      value: `${fmtBytes(v.free)} free of ${fmtBytes(v.total)}`,
      hint: `${v.uses.join(', ')} (${v.paths.join(', ')}). ${v.low ? 'Less than' : 'An update needs roughly'} ${fmtBytes(s.disk.needed)}: ${s.disk.basis}.`,
    }))
  }
  const last = s.rollback.points[0]
  rows.push(!s.rollback.available
    ? { id: 'rollback', label: 'Last rollback point', tone: 'none', value: NOT_AVAILABLE, hint: s.rollback.reason }
    : last
      ? {
          id: 'rollback', label: 'Last rollback point', tone: 'ok',
          value: `Proxer ${last.version}, saved ${day(last.created)}${last.size ? `, ${fmtBytes(last.size)}` : ''}`,
          hint: `${last.name}${s.rollback.points.length > 1 ? ` (and ${s.rollback.points.length - 1} older)` : ''}. Back to it: proxer-rollback, which replaces everything saved since then. As listed by the last update.`,
        }
      : { id: 'rollback', label: 'Last rollback point', tone: 'none', value: 'none yet', hint: 'The next update saves one before it changes anything.' })
  rows.push({
    id: 'host', label: 'Container snapshot and host storage', tone: 'none',
    value: s.host.available ? '' : NOT_AVAILABLE, hint: s.host.reason,
  })
  return rows
}
