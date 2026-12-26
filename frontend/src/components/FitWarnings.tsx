import { Fragment } from 'react'
import type { FitWarning } from '../types'

const LABEL: Record<FitWarning['kind'], string> = { memory: 'Memory', disk: 'Disk', cores: 'Cores', address: 'Address' }

function title(warnings: FitWarning[]) {
  const known = warnings.filter((w) => !w.unknown)
  if (!known.length) return 'It may not fit'
  return known.every((w) => w.kind === 'address') ? 'An address is taken' : 'It does not fit'
}

/** One line per finding: what holds for several machines (the memory of their node, the space on a storage) is said once. */
function lines(warnings: FitWarning[]) {
  const out = new Map<string, FitWarning[]>()
  for (const w of warnings) {
    const key = w.together ? `${w.kind} ${w.together}` : `${w.vm} ${w.kind} ${w.text}`
    out.set(key, [...(out.get(key) ?? []), w])
  }
  return [...out.entries()].map(([key, all]) => ({ key, vms: all.map((w) => w.vm), kind: all[0].kind, text: all.length > 1 ? all[0].together : all[0].text }))
}

/** What does not fit on Proxmox, or of which Proxmox does not say whether it does. `named`: more than one machine is meant. */
export default function FitWarnings({ warnings, named }: { warnings?: FitWarning[]; named?: boolean }) {
  if (!warnings?.length) return null
  return (
    <div className="warn fit-warnings" role="status">
      <strong>{title(warnings)}</strong>
      <ul>
        {lines(warnings).map((l) => (
          <li key={l.key}>
            {named && <>{l.vms.map((vm, i) => <Fragment key={vm}>{i > 0 && ', '}<strong className="mono">{vm}</strong></Fragment>)} </>}
            {LABEL[l.kind]}: {l.text}
          </li>
        ))}
      </ul>
    </div>
  )
}
