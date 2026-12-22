import { Card, Empty } from '../components/ui'
import type { HostSupport } from '../types'
import HostSupported from './HostSupported'

const STEPS: [string, string][] = [
  ['Add the host', 'Name, address and the login Proxer uses. This only writes the spec; nothing happens on the machine.'],
  ['Run the bootstrap package', 'Download it from the host’s page, unpack it on the machine and run it there. It sets up Proxer’s login and nothing else.'],
  ['Check the connection', 'Proxer logs in once and reads the system’s facts. From then on runs include the host.'],
]

/** The list of hardware while it is empty: how a machine that already runs gets here, and which ones can. */
export default function HostIntro({ support }: { support: HostSupport }) {
  return (
    <>
      <Card>
        <Empty title="No hardware yet">Bring a Linux machine that already runs, such as a Raspberry Pi or a thin client, under Proxer’s management in three steps:</Empty>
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
