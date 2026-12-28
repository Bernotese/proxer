import DocsLink from '../components/DocsLink'
import { Card, Empty } from '../components/ui'
import type { HostSupport } from '../types'
import HostSupported from './HostSupported'

const STEPS: [string, string][] = [
  ['Add the host', 'Name, address and login.'],
  ['Run the bootstrap package', 'It sets up Proxer’s login on the machine, nothing else.'],
  ['Check the connection', 'From then on runs include the host.'],
]

/** The list of hardware while it is empty: how a machine that already runs gets here, and which ones can. */
export default function HostIntro({ support }: { support: HostSupport }) {
  return (
    <>
      <Card>
        <Empty title="No hardware yet">Manage a Linux machine that already runs, such as a Raspberry Pi, in three steps. <DocsLink to="hosts" /></Empty>
        <ol className="host-intro">
          {STEPS.map(([title, text], i) => (
            <li key={title}><span className="ro-num">{i + 1}</span><div><strong>{title}</strong><div className="muted small">{text}</div></div></li>
          ))}
        </ol>
      </Card>
      <Card title="Supported systems"><HostSupported support={support} /></Card>
    </>
  )
}
