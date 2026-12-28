import ConnectionPage from './ConnectionPage'
import { connectionState, connOf, useConnections } from './connections'
import ProxySection from './IntegrationProxy'
import { useRole } from '../me'

/** The proxy hosts of every proxy connection. */
export default function Proxy({ only }: { only?: string }) {
  const { canWrite } = useRole()
  const data = useConnections('proxy')
  return (
    <ConnectionPage title="Proxy" path="proxy" only={only} data={data} kind="proxy"
      intro="Which name leads to which machine, and with which certificate."
      empty={{ title: 'No proxy connected', text: 'Connect Nginx Proxy Manager, and Proxer manages its proxy hosts and hands it renewed certificates.' }}
      help={{ check: 'Compare the proxy hosts and certificates on the proxy with what Proxer wants. Changes nothing.', apply: 'Create and update the proxy hosts, upload renewed certificates, remove Proxer’s own hosts that are no longer wanted. Conflicts are left alone.' }}>
      {(d) => <ProxySection conn={connOf(d)} said={connectionState(d).why} canWrite={canWrite} onSaved={data.replace} />}
    </ConnectionPage>
  )
}
