import ConnectionPage from './ConnectionPage'
import { connOf, useConnections } from './connections'
import ProxySection from './IntegrationProxy'
import { useRole } from '../me'

/** The proxy hosts of every proxy connection. */
export default function Proxy({ only }: { only?: string }) {
  const { canWrite } = useRole()
  const data = useConnections('proxy')
  return (
    <ConnectionPage title="Proxy" path="proxy" only={only} data={data} kind="proxy"
      intro="Which name leads to which machine on your reverse proxy, and with which certificate. Each host is a step of a job; the proxy changes when the job or an apply runs."
      empty={{ title: 'No proxy connected', text: 'Connect Nginx Proxy Manager, and Proxer manages its proxy hosts and hands it renewed certificates.' }}
      help={{ check: 'Compare the proxy hosts and certificates on the proxy with what Proxer wants. Changes nothing.', apply: 'Create and update the proxy hosts, upload renewed certificates, remove Proxer’s own hosts that are no longer wanted. Conflicts are left alone.' }}>
      {(d) => <ProxySection conn={connOf(d)} said={d.status?.message} canWrite={canWrite} onSaved={data.replace} />}
    </ConnectionPage>
  )
}
