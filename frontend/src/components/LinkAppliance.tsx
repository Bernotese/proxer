import { useEffect, useState } from 'react'
import { api } from '../api'
import { webParts } from '../foreign'
import { NAME_OK } from '../pages/machineSteps'
import { go } from '../router'
import type { ForeignGuest, IntegrationOut } from '../types'
import DocsLink from './DocsLink'
import { ErrorBox, Field, Led, Modal } from './ui'

const IPV4 = /^\d{1,3}(\.\d{1,3}){3}$/

type Step = { what: string; error?: string; job?: string }

/**
 * A machine that is on Proxmox becomes one of the workspace, as an appliance: Proxer knows its name, address and link and leaves
 * it alone. A check, a DNS record and a proxy host are asked for in the same dialog and are made one after the other, so one
 * that fails does not take the rest with it; what became of each is said at the end.
 */
export default function LinkAppliance({ guest, onClose, onLinked }: { guest: ForeignGuest; onClose: () => void; onLinked: () => void }) {
  const [name, setName] = useState(guest.suggested_name)
  const [address, setAddress] = useState('')
  const [web, setWeb] = useState('')
  const [watch, setWatch] = useState(true)
  const [conns, setConns] = useState<IntegrationOut[]>([])
  const [dns, setDns] = useState('')
  const [record, setRecord] = useState('')
  const [proxy, setProxy] = useState('')
  const [domain, setDomain] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<Step[] | null>(null)
  useEffect(() => { api.integrations().then((r) => setConns(r.integrations.filter((i) => i.enabled))).catch(() => {}) }, [])

  const dnsConns = conns.filter((c) => c.capabilities.includes('dns')), proxyConns = conns.filter((c) => c.capabilities.includes('proxy'))
  const container = guest.type === 'lxc'
  const link = web.trim(), parts = link ? webParts(link) : null
  const badName = !NAME_OK.test(name), badAddress = !!address.trim() && !IPV4.test(address.trim()), badWeb = !!link && !parts
  // a check needs an address that is known now: the one typed here, or a name in the link
  const watchable = !!parts && (!link.includes('{address}') || !!address.trim())
  // a container's address is known to Proxmox, that of a VM only when it is typed
  const needsAddress = !container && !address.trim() && (!!dns || !!proxy)
  const missing = (!!dns && !record.trim()) || (!!proxy && (!domain.trim() || !parts)) || needsAddress
  const zone = (id: string) => String((conns.find((c) => c.id === id)?.config as { zone?: string } | undefined)?.zone ?? '')

  const save = async () => {
    if (busy || badName || badAddress || badWeb || missing) return
    setBusy(true); setError(null)
    try { await api.linkAppliance(guest.vmid, { name, address: address.trim() || null, web: link || null }) } catch (e) { setError((e as Error).message); setBusy(false); return }
    onLinked()
    const out: Step[] = [{ what: `${name} is in Proxer. Nothing on Proxmox was changed.` }]
    const also = async (what: string, call: () => Promise<unknown>, job?: string) => {
      try { await call(); out.push({ what, job }) } catch (e) { out.push({ what, error: (e as Error).message }) }
    }
    if (watch && watchable) await also('Checked in the background, under External services', () => api.saveIntegration({
      id: name, name, type: 'web', endpoint: link.replace('{address}', address.trim()), credentials: { secret: null, username: null }, tls: { verify: false, ca: null }, enabled: true, config: {} }, true))
    if (dns) await also(`DNS record ${record.trim()}`, () => api.addDnsRecord(dns, { name: record.trim(), vm: name }), 'dns-records')
    if (proxy) await also(`Proxy host ${domain.trim()}`, () => api.addProxyHost(proxy, { domains: [domain.trim()], vm: name, scheme: parts!.scheme, forward_port: parts!.port, websockets: true, block_exploits: true }), 'proxy-hosts')
    setBusy(false)
    if (out.length > 1) setDone(out); else go(`/vms/${encodeURIComponent(name)}`)
  }

  const jobs = [...new Set((done ?? []).flatMap((s) => (s.job && !s.error ? [s.job] : [])))]
  if (done) return (
    <Modal className="narrow" title={`${name} is linked`} onClose={onClose}>
      <ul className="plain-list stack-tight">
        {done.map((s) => <li key={s.what}><Led tone={s.error ? 'bad' : 'ok'} /> {s.what}{s.error && <span className="bad-text">: not saved. {s.error}</span>}</li>)}
      </ul>
      {jobs.length > 0 && <p className="jobs-note">Saved, not made yet: {jobs.length > 1 ? 'the jobs' : 'the job'} {jobs.map((j, i) => <span key={j}>{i > 0 && ' and '}<a href={`#/jobs/def/${j}`}>{j}</a></span>)} {jobs.length > 1 ? 'make them' : 'makes it'} with the next run.</p>}
      <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
        <button onClick={onClose}>Close</button>
        <button className="primary" onClick={() => go(`/vms/${encodeURIComponent(name)}`)}>Open the machine</button>
      </div>
    </Modal>
  )
  return (
    <Modal title={`Link ${guest.name || guest.vmid} as an appliance`} onClose={() => { if (!busy) onClose() }}>
      <form onSubmit={(e) => { e.preventDefault(); void save() }}>
        <div className="stack">
          <p>For a system you set up in its own interface. Proxer never logs in to it, and changes nothing on Proxmox until an admin hands it over. Backups by Proxer need that too. <DocsLink to="appliances" /></p>
          <ErrorBox error={error} />
          <Field label="Name in Proxer" hint={badName ? 'Lowercase letters, digits and hyphens; starts with a letter, ends with a letter or digit.' : undefined}>
            <input className="mono" value={name} autoFocus aria-invalid={badName} onChange={(e) => setName(e.target.value.trim().toLowerCase())} />
          </Field>
          <Field label="IP address" hint={badAddress ? 'An IPv4 address, such as 192.0.2.10.' : container ? 'Optional: Proxmox tells it while the container runs.' : 'Proxer cannot find it out for this VM. DNS and proxy need it.'}>
            <input className="mono" value={address} aria-invalid={badAddress} placeholder="192.0.2.10" onChange={(e) => setAddress(e.target.value)} />
          </Field>
          <Field label="Web interface" hint={badWeb ? 'A web address, with http:// or https://.' : 'Optional. {address} stands for its IP address.'}>
            <input className="mono" value={web} aria-invalid={badWeb} placeholder="https://{address}:8443" onChange={(e) => setWeb(e.target.value)} />
          </Field>
          {link && <label className="check"><input type="checkbox" checked={watch && watchable} disabled={!watchable} onChange={(e) => setWatch(e.target.checked)} />
            <span>Check that it answers <span className="muted small">{watchable ? 'every few minutes, without a login' : 'needs the IP address'}</span></span></label>}
          {dnsConns.length > 0 && (
            <div className="app-pair">
              <Field label="DNS record"><select value={dns} onChange={(e) => { setDns(e.target.value); if (e.target.value && !record) setRecord([name, zone(e.target.value)].filter(Boolean).join('.')) }}>
                <option value="">none</option>{dnsConns.map((c) => <option key={c.id} value={c.id}>{c.name || c.id}</option>)}</select></Field>
              {dns && <Field label="Name"><input className="mono" value={record} onChange={(e) => setRecord(e.target.value)} /></Field>}
            </div>
          )}
          {proxyConns.length > 0 && (
            <div className="app-pair">
              <Field label="Proxy host" hint={proxy && !parts ? 'Needs the web interface above: it says where the proxy leads.' : undefined}><select value={proxy} onChange={(e) => { setProxy(e.target.value); if (e.target.value && !domain) setDomain(record) }}>
                <option value="">none</option>{proxyConns.map((c) => <option key={c.id} value={c.id}>{c.name || c.id}</option>)}</select></Field>
              {proxy && <Field label="Domain"><input className="mono" value={domain} onChange={(e) => setDomain(e.target.value)} /></Field>}
            </div>
          )}
          {needsAddress && <p className="warn-text small" role="note">A DNS record and a proxy host need the IP address.</p>}
        </div>
        <div className="row gap modal-foot" style={{ justifyContent: 'flex-end' }}>
          <button type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={busy || badName || badAddress || badWeb || missing}>{busy ? 'Linking…' : 'Link'}</button>
        </div>
      </form>
    </Modal>
  )
}
