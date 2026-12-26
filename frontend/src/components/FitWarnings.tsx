import type { FitWarning } from '../types'

const LABEL: Record<FitWarning['kind'], string> = { memory: 'Memory', disk: 'Disk', cores: 'Cores', address: 'Address' }

/** What does not fit on Proxmox, or of which Proxmox does not say whether it does. `named`: more than one machine is meant. */
export default function FitWarnings({ warnings, named }: { warnings?: FitWarning[]; named?: boolean }) {
  if (!warnings?.length) return null
  return (
    <div className="warn fit-warnings" role="status">
      <strong>{warnings.every((w) => w.unknown) ? 'It may not fit' : 'It does not fit'}</strong>
      <ul>
        {warnings.map((w) => <li key={`${w.vm} ${w.kind} ${w.text}`}>{named && <><strong className="mono">{w.vm}</strong> </>}{LABEL[w.kind]}: {w.text}</li>)}
      </ul>
    </div>
  )
}
