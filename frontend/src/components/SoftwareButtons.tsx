import { Icon } from './icons'

/**
 * The two actions on a machine's software, named so that it is clear which one changes something:
 * "Check software" (job `check`, read-only) and "Roll out software" (job `configure`, runs the modules).
 * The third word of the family is "Review rollout" (see RunButtons): a page, not a run.
 */
const SOFTWARE = {
  check: { job: 'check', label: 'Check software', icon: 'eye', effect: 'report what the modules would change. Changes nothing.' },
  apply: { job: 'configure', label: 'Roll out software', icon: 'wrench', effect: 'run the modules and change what differs.' },
} as const
type SoftwareAction = keyof typeof SOFTWARE
export type SoftwareJob = (typeof SOFTWARE)[SoftwareAction]['job']

/** Label, target and effect in one line: the tooltip of the button. */
const softwareTitle = (kind: SoftwareAction, target: string) => `${SOFTWARE[kind].label} on ${target}: ${SOFTWARE[kind].effect}`

/**
 * The pair of buttons for one machine or host. `onRun` gets the job action to start (`check` or `configure`).
 * `blocked`: why the buttons cannot be used right now; it disables them and replaces the tooltip.
 * Only for who may write: the caller hides the pair from viewers, as both start a run.
 */
export default function SoftwareButtons({ target, onRun, blocked }: { target: string; onRun: (job: SoftwareJob) => void; blocked?: string | null }) {
  return (
    <>
      {(['check', 'apply'] as const).map((kind) => (
        <button key={kind} disabled={!!blocked} title={blocked || softwareTitle(kind, target)} aria-label={`${SOFTWARE[kind].label} on ${target}`}
          onClick={() => onRun(SOFTWARE[kind].job)}>
          <Icon name={SOFTWARE[kind].icon} />{SOFTWARE[kind].label}
        </button>
      ))}
    </>
  )
}
