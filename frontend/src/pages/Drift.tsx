import { useEffect, useState } from 'react'
import { seen } from '../answers'
import { api, type ApiError } from '../api'
import DocsLink from '../components/DocsLink'
import GoodToKnow from '../components/GoodToKnow'
import { show } from '../components/PlanTable'
import RunButtons from '../components/RunButtons'
import { DiffView } from '../components/HubBits'
import { StateFacts } from '../components/StateList'
import { useStateList } from '../stateList'
import { Badge, Card, ErrorBox, Led } from '../components/ui'
import { RolloutViews } from '../components/Views'
import { hrefOf } from '../machines'
import { useRole } from '../me'
import { go } from '../router'
import type { Drift, MachineRef } from '../types'
import { when } from './jobUtils'

/** Drift rows that are not a setting to put back: a VM without a spec, or a spec without its VM. */
const ORPHAN = ['destroy', 'missing']
/** Where a difference is, in the words of the other pages. */
const LEVEL: Record<Drift['items'][number]['level'], string> = { infra: 'Proxmox', guest: 'software' }
/** "content differs", and the diff of the file below it. */
const splitDiff = (note = '') => { const at = note.search(/^--- /m); return at < 0 ? [note, ''] : [note.slice(0, at).trim(), note.slice(at)] }
/** What the API never adopts, and what to do about it instead. */
const NOT_ADOPTED: Record<string, string> = {
  sshkeys: 'Proxer cannot adopt keys. To keep one, add it to “SSH public keys” of the machine; revert takes it off.',
  name: 'Proxer cannot adopt a name. To keep it, rename the machine on the page Machines; revert puts the old one back.',
}

/** The last drift check: what differs between the spec and reality, and what to do about each. `only`: the machine in the address. */
export default function DriftPage({ only }: { only?: string }) {
  const [drift, setDrift] = useState(() => seen<Drift>('/api/drift'))
  const [error, setError] = useState<string | null>(null)
  const [machines, setMachines] = useState<MachineRef[]>([])
  const { can } = useRole()
  const load = () => api.drift().then(setDrift).catch((e) => setError(e.message))
  useEffect(() => { api.machines().then(setMachines).catch(() => {}) }, [])
  // a drift check that ends elsewhere (schedule, another tab) shows up here without a reload
  useEffect(() => { load(); const t = window.setInterval(load, 30000); return () => window.clearInterval(t) }, [])

  const adopt = async (vm: string, field: string, expected: unknown) => {
    setError(null)
    // The value shown in the row goes along: if Proxmox has another one by now, the API adopts nothing (409)
    // and says what it is. The API drops the adopted row from the stored report; read it again.
    try { await api.adopt(vm, field, expected); await load() } catch (e) {
      const stale = (e as ApiError).status === 409
      setError(`${(e as Error).message}${stale ? ' Run “Check drift” again to see the current state.' : ''}`); load()
    }
  }
  const fix = async (vm: string) => {
    try { const j = await api.startJob('configure', vm); go(`/jobs/${j.id}`) } catch (e) { setError((e as Error).message) }
  }

  const hit = new Set((drift?.items ?? []).map((i) => i.vm)).size
  const count = `${hit} ${hit === 1 ? 'machine' : 'machines'}`
  // one machine after the other, each with its part on Proxmox first
  const items = (drift?.items ?? []).filter((i) => !only || i.vm === only).sort((a, b) => a.vm.localeCompare(b.vm) || b.level.localeCompare(a.level))
  const list = useStateList(items, (i) => i.level, () => false)
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Drift</h1>
          <p>Where the machines differ from what is saved. <DocsLink to="drift" /></p>
        </div>
        <div className="row gap wrap"><RolloutViews at="drift" vm={only} /><RunButtons /></div>
      </header>
      <ErrorBox error={error ?? (!drift || drift.ok ? null : drift.error ?? 'Drift check failed')} />
      <GoodToKnow ids={['drift']} />
      {drift && (
        <p className="status-line">
          <Led tone={drift.items.length ? 'drift' : drift.checked && drift.ok ? 'ok' : 'none'} />
          {drift.checked ? `Checked ${when(drift.checked)}` : 'Not checked yet'}{drift.items.length > 0 && `, ${drift.items.length} ${drift.items.length === 1 ? 'difference' : 'differences'} on ${count}`}
        </p>
      )}
      {only && <p className="muted">Only <strong>{only}</strong> is shown. <a href="#/rollout/~drift">Show all machines</a></p>}
      {drift && (
        <Card>
          {items.length === 0
            ? <p className="muted">{!drift.checked ? 'Run “Check drift” to compare Proxmox and the guests with the spec.' : !drift.ok ? 'The last check did not finish, so there may be differences that are not listed.' : only ? `${only} matches its spec.` : 'Proxmox and the guests match the spec.'}</p>
            : (<>
            <StateFacts of="differences" filter={list.filter} onFilter={list.setFilter} states={[
              { id: 'infra', tone: 'drift', word: 'on Proxmox', n: list.count('infra') }, { id: 'guest', tone: 'drift', word: 'in the software of a machine', n: list.count('guest') }]} />
            <table className="table fold">
              <thead><tr><th>Machine</th><th>Where</th><th>What</th><th>Now → wanted</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {list.rows.map((it, i) => { const [note, diff] = splitDiff(it.note); return (
                  <tr key={i}>
                    <td className="token">{machines.some((m) => m.name === it.vm) ? <a href={hrefOf(machines, it.vm)}><strong>{it.vm}</strong></a> : <strong>{it.vm}</strong>}</td>
                    <td><Badge tone="drift">{LEVEL[it.level]}</Badge>{!['update', 'drift'].includes(it.kind) && <> <span className="muted small">{it.kind}</span></>}</td>
                    <td className="small">{it.level === 'guest' ? `${it.module} / ${it.step}` : it.spec_field ?? ''}{note && <div className="muted small" style={{ whiteSpace: 'pre-wrap' }}>{note}</div>}{diff && <details className="ro-fold"><summary>What differs</summary><DiffView diff={diff} /></details>}{it.level === 'infra' && it.field && NOT_ADOPTED[it.field] && <div className="muted small">{NOT_ADOPTED[it.field]}</div>}</td>
                    <td className="small mono token">{it.field ? <><strong>{show(it.current)}</strong> → {show(it.desired)}</> : ''}</td>
                    <td className="fold-end">
                      <div className="vm-actions">
                        {can(it.vm) && it.level === 'infra' && it.field && !NOT_ADOPTED[it.field] && <button title="Adopt: write what Proxmox has into the spec (one commit)" onClick={() => adopt(it.vm, it.field!, it.current)}>Adopt</button>}
                        {it.level === 'infra' && !ORPHAN.includes(it.kind) && <button title="Revert: open the rollout page for this machine, review the plan, then apply the spec to Proxmox" onClick={() => go(`/rollout/${encodeURIComponent(it.vm)}`)}>Revert…</button>}
                        {it.level === 'infra' && ORPHAN.includes(it.kind) && <button title={it.kind === 'destroy' ? 'This VM is on Proxmox but no longer in the spec: destroy it from the rollout page, or add it to the spec again' : 'This VM is in the spec but not on Proxmox: see the plan on the rollout page'} onClick={() => go('/rollout')}>Open rollout</button>}
                        {can(it.vm) && it.level === 'guest' && <button title={`Fix: roll out the software on ${it.vm} (runs all its modules)`} onClick={() => fix(it.vm)}>Fix</button>}
                      </div>
                    </td>
                  </tr>
                ) })}
              </tbody>
            </table>
            </>)}
        </Card>
      )}
    </>
  )
}
