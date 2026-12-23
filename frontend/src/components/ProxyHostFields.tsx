import { useEffect, useState } from 'react'
import { api } from '../api'
import { SWITCHES, blankHost, certLabel, hostOptions } from '../proxyHosts'
import type { MachineRef, ProxyHostOpts, ProxyHostSpec, ProxyOptions, SecretMeta } from '../types'
import { Field, ListInput } from './ui'

/** The options of a job step `proxy-host`: domains, target (a machine or a host), certificate, switches. `conn`: the
 *  proxy it is about, whose own certificates and access lists are offered. */
export function ProxyHostFields({ conn, host, vms, taken, onChange }: {
  conn?: string | null; host: ProxyHostOpts; vms: MachineRef[]; taken?: string; onChange: (h: ProxyHostOpts) => void
}) {
  const h: ProxyHostSpec = { ...blankHost(), ...host }
  const [picked, setMode] = useState<'vm' | 'host'>(host.forward_host || !vms.length && !host.vm ? 'host' : 'vm')
  // where it leads decides; what was picked counts only while that is empty
  const mode = host.vm ? 'vm' : host.forward_host ? 'host' : picked
  const [options, setOptions] = useState<ProxyOptions | null>(null)
  const [optError, setOptError] = useState<string | null>(null)
  const [secrets, setSecrets] = useState<SecretMeta[]>([])
  useEffect(() => {
    if (conn) api.proxyOptions(conn).then(setOptions).catch((e) => setOptError((e as Error).message))
    api.secrets().then((s) => setSecrets(s.filter((x) => x.kind === 'certificate'))).catch(() => {})
  }, [conn])

  const set = (patch: Partial<ProxyHostSpec>) => {
    const n = { ...h, ...patch }
    // the rules the proxy applies itself: switches that need a certificate (or each other) go off with it
    if (!n.certificate) { n.ssl_forced = false; n.http2 = false }
    if (!n.ssl_forced) n.hsts = false
    if (!n.hsts) n.hsts_subdomains = false
    onChange(hostOptions(n))
  }
  const own = (options?.certificates ?? []).filter((c) => !c.secret)
  const cert = h.certificate ?? ''
  const known = !cert || secrets.some((s) => s.name === cert) || own.some((c) => c.ref === cert)
  const lists = [...new Set([...(options?.access_lists ?? []), ...(h.access_list ? [h.access_list] : [])])]
  const disabled = (k: keyof ProxyHostSpec) => (k === 'ssl_forced' || k === 'http2' ? !h.certificate : k === 'hsts' ? !h.ssl_forced : k === 'hsts_subdomains' ? !h.hsts : false)
  return (
    <div className="form">
      {optError && <p className="warn-text small" role="status">The proxy could not be read ({optError}): its own certificates and access lists are not offered.</p>}
      <Field label="Domain names" hint={taken ? `${taken} is already in another proxy host.` : 'One per line or comma separated. The set of domains identifies the host: Proxer finds it again by them.'}>
        <ListInput className="mono" value={h.domains} placeholder="git.example.com" onChange={(domains) => set({ domains })} />
      </Field>
      <div className="row gap wrap">
        <Field label="Scheme" hint="How the proxy talks to the target.">
          <select value={h.scheme} onChange={(e) => set({ scheme: e.target.value as ProxyHostSpec['scheme'] })}><option>http</option><option>https</option></select>
        </Field>
        <Field label="Target">
          <select value={mode} onChange={(e) => { setMode(e.target.value as 'vm' | 'host'); set({ vm: null, forward_host: null }) }}>
            <option value="vm">a machine of Proxer</option>
            <option value="host">a host name or address</option>
          </select>
        </Field>
        {mode === 'vm' ? (
          <Field label="Machine" hint="Its address is looked up at every check and apply: a VM’s static address, else the one Proxer last saw; a physical host’s own address.">
            <select value={h.vm ?? ''} onChange={(e) => set({ vm: e.target.value || null })}>
              <option value="" disabled>Choose…</option>
              {h.vm && !vms.some((v) => v.name === h.vm) && <option value={h.vm}>{h.vm} (not in the workspace)</option>}
              {vms.map((v) => <option key={v.name} value={v.name}>{v.name}{v.address ? ` (${v.address})` : ''}</option>)}
            </select>
          </Field>
        ) : (
          <Field label="Host" hint="Without scheme, port or path."><input className="mono" value={h.forward_host ?? ''} placeholder="192.168.1.20" onChange={(e) => { setMode('host'); set({ forward_host: e.target.value }) }} /></Field>
        )}
        <Field label="Port"><input className="num" type="number" min={1} max={65535} value={h.forward_port || ''} onChange={(e) => set({ forward_port: Number(e.target.value) })} /></Field>
      </div>
      <Field label="Certificate" hint="From the secret store: Proxer uploads it to the proxy and replaces it there when the store holds a newer one. On the proxy: one it issued or holds itself; Proxer only assigns it.">
        <select value={cert} onChange={(e) => set({ certificate: e.target.value || null })}>
          <option value="">none (http only)</option>
          {!known && <option value={cert}>{certLabel(cert)}</option>}
          {secrets.length > 0 && <optgroup label="Secret store">{secrets.map((s) => <option key={s.name} value={s.name}>{s.name}{s.info.dns_names?.length ? ` (${s.info.dns_names.slice(0, 3).join(', ')})` : ''}</option>)}</optgroup>}
          {own.length > 0 && <optgroup label="On the proxy">{own.map((c) => <option key={c.id} value={c.ref}>{c.name || `#${c.id}`}{c.custom ? ' (custom)' : ' (issued by the proxy)'}</option>)}</optgroup>}
        </select>
      </Field>
      <div className="row gap wrap">
        {SWITCHES.map(([k, label, hint]) => (
          <label key={k} className="check" title={hint}><input type="checkbox" checked={!!h[k]} disabled={disabled(k)} onChange={(e) => set({ [k]: e.target.checked } as Partial<ProxyHostSpec>)} /> {label}</label>
        ))}
      </div>
      <div className="row gap wrap">
        <Field label="Access list" hint="By its name on the proxy. Access lists are edited there.">
          <select value={h.access_list ?? ''} onChange={(e) => set({ access_list: e.target.value || null })}>
            <option value="">publicly accessible</option>
            {lists.map((n) => <option key={n}>{n}</option>)}
          </select>
        </Field>
        <label className="check"><input type="checkbox" checked={h.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
      </div>
      <Field label="Advanced configuration (optional)" hint="Extra nginx configuration for this host, as in NPM’s Advanced tab. NPM lets only administrators set it.">
        <textarea className="mono" rows={3} spellCheck={false} value={h.advanced_config} onChange={(e) => set({ advanced_config: e.target.value })} />
      </Field>
    </div>
  )
}
