import { go } from '../router'
import { useRole } from '../me'
import Audit from './Audit'
import History from './History'

/**
 * #/history and #/audit: one page with a switch, the commits of the workspace and the audit log. The audit log is for
 * admins only; everybody else gets the commits at both addresses. `open`: the commit to show opened.
 */
export default function HistoryPage({ side, open }: { side: 'changes' | 'audit'; open?: string }) {
  const { me, admin } = useRole()
  // who is logged in is not known yet: ask for nothing that may turn out to be closed
  const unknown = side === 'audit' && !me
  const audit = side === 'audit' && admin
  return (
    <>
      <header className="page-head">
        <div>
          <h1>History</h1>
          {!unknown && <p>{audit
            ? 'Who changed or started what, newest first: in the web UI, over the API or MCP, on the command line or on a schedule. What a change looked like is in the commit it links to.'
            : 'Every change made in the UI, through the API or by hand becomes a git commit in the workspace. Open a commit to see its files and what changed in them.'}</p>}
        </div>
        {admin && (
          <div className="segmented" role="group" aria-label="What to show">
            <button className={audit ? '' : 'active'} aria-pressed={!audit} onClick={() => go('/history')}>Changes</button>
            <button className={audit ? 'active' : ''} aria-pressed={audit} onClick={() => go('/audit')}>Audit log</button>
          </div>
        )}
      </header>
      {unknown ? <p className="muted">Loading…</p> : audit ? <Audit /> : <History open={open} />}
    </>
  )
}
