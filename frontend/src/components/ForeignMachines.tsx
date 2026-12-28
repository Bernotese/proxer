import { useState } from 'react'
import { useRole } from '../me'
import { gb } from '../pages/machineSteps'
import { proxmoxLinks } from '../proxmoxLinks'
import type { ForeignGuest, ForeignGuests, MachineState, VMStatus } from '../types'
import DocsLink from './DocsLink'
import LinkAppliance from './LinkAppliance'
import { fmtUptime } from './LiveStatus'
import { IconTile, KIND_LOOK } from './looks'
import RowMenu, { type MenuEntry } from './RowMenu'
import StateLine, { NextStep } from './StateLine'
import { CodeBlock, Led } from './ui'

/** Machines that left Proxer and still run on Proxmox. Only a rollout removes them, after a question. */
export function Leftovers({ machines }: { machines: MachineState[] }) {
  if (machines.length === 0) return null
  return (
    <section className="mlist" aria-label="Left on Proxmox">
      <div className="mlist-head"><h2>Left on Proxmox</h2><span>removed from Proxer, still there</span></div>
      <div className="mlist-rows">
        {machines.map((m) => (
          <article key={`${m.name}-${m.vmid}`} className="mrow" aria-label={m.name}>
            <span className="mrow-kind"><IconTile look={KIND_LOOK[m.kind]} size={16} /></span>
            <div className="mrow-id"><span className="mrow-label">{m.name}</span></div>
            <div className="mrow-status"><StateLine s={m} /><NextStep s={m} small /></div>
            <div className="mrow-net"><span className="sub-line">{m.vmid ? `${m.kind === 'container' ? 'CT' : 'VM'} ${m.vmid}` : ''}</span></div>
          </article>
        ))}
      </div>
    </section>
  )
}

/**
 * The machines on Proxmox that are not Proxer's, to look at only. Linking one as an appliance or importing it makes it a machine
 * of the list above. Without the right to see them the section says so and has the command that gives it.
 */
export default function ForeignMachines({ found, guests, proxmox, onLinked }: { found: ForeignGuests; guests: ForeignGuest[]; proxmox: string; onLinked: () => void }) {
  const { canWrite, admin } = useRole()
  const [linking, setLinking] = useState<ForeignGuest | null>(null)
  const blind = found.ok && found.sees_all === false
  if (guests.length === 0 && !(blind && admin)) return null
  const entries = (g: ForeignGuest): MenuEntry[] => {
    const links = proxmoxLinks(proxmox, { found: true, vmid: g.vmid, node: g.node } as VMStatus, { type: g.type === 'lxc' ? 'container' : 'vm', name: g.name })
    return [
      ...(canWrite && g.linkable ? [
        { label: 'Link as an appliance…', icon: 'link', note: 'Proxer knows it, and never logs in to it.', onPick: () => setLinking(g) },
        { label: 'Import…', icon: 'down', note: 'As a machine Proxer can set up, once it is handed over.', href: `#/import/${g.vmid}` }] as MenuEntry[] : []),
      ...(links ? [{ label: 'Open in Proxmox', icon: 'link', href: links.page, external: true }] as MenuEntry[] : []),
    ]
  }
  return (
    <section className="mlist foreign" aria-label="Not in Proxer">
      <div className="mlist-head"><h2>Not in Proxer</h2><span>{guests.length > 0 ? `${guests.length} on Proxmox, only to look at. Proxer never changes them.` : 'Machines somebody else made on Proxmox'} <DocsLink to="import" /></span></div>
      {guests.length > 0 && <div className="mlist-rows">
        {guests.map((g) => {
          const kind = g.type === 'lxc' ? 'container' : 'vm', on = g.status === 'running', menu = entries(g)
          return (
            <article key={g.vmid} className="mrow" aria-label={g.name || String(g.vmid)}>
              <span className="mrow-kind"><IconTile look={KIND_LOOK[kind]} size={16} /></span>
              <div className="mrow-id"><span className="mrow-label">{g.name || 'Without a name'}</span>
                {g.tags.length > 0 && <div className="chips small">{g.tags.map((t) => <span key={t} className="chip tag">#{t}</span>)}</div>}</div>
              <div className="mrow-status"><span className="mrow-state off"><Led tone="none" /><span>Not in Proxer</span></span>
                {g.reason && <span className="sub-line wrap">{g.reason}</span>}
                <span className={`mrow-state${on ? '' : ' off'}`}><Led tone={on ? 'ok' : 'off'} /><span>{g.status}{on && g.uptime ? ` ${fmtUptime(g.uptime)}` : ''}</span></span></div>
              <div className="mrow-net"><span className="sub-line">{kind === 'container' ? 'CT' : 'VM'} {g.vmid}</span><span className="sub-line">on {g.node}</span></div>
              <div className="mrow-hw"><span className="mrow-size">{g.cores ?? '?'} CPU, {gb(g.memory_mb)}</span>{g.disk_gb > 0 && <span className="sub-line">{g.disk_gb} GB disk</span>}</div>
              <div className="mrow-actions">{menu.length > 0 && <RowMenu of={g.name || String(g.vmid)} entries={menu} />}</div>
            </article>
          )
        })}
      </div>}
      {blind && admin && (
        <details className="foreign-hint">
          <summary>Proxmox shows Proxer only its own pool. Show the others too</summary>
          <p className="muted small">Run this as root on the Proxmox host. Proxer can then read what every VM and container is, and nothing more: what it may change stays the same.</p>
          <CodeBlock code={found.command} />
        </details>
      )}
      {linking && <LinkAppliance guest={linking} onClose={() => setLinking(null)} onLinked={onLinked} />}
    </section>
  )
}
