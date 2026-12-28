import { go } from '../router'
import { useRole } from '../me'
import Audit from './Audit'
import History from './History'
import DocsLink from '../components/DocsLink'

/**
 * #/history and #/audit: one page with a switch, the commits of the workspace and the audit log. The audit log is for
 * admins only; everybody else gets the commits at both addresses. `open`: the commit to show opened.
 */
export default function HistoryPage({ side, open, file }: { side: 'changes' | 'audit'; open?: string; file?: string }) {
  const { me, admin } = useRole()
  // who is logged in is not known yet: ask for nothing that may turn out to be closed
  const unknown = side === 'audit' && !me
  const audit = side === 'audit' && admin
  return (
    <>
      <header className="page-head">
        <div>
          <h1>History</h1>
                    {!unknown && <p>{audit ? 'Who changed or started what, newest first.' : 'Every change is a git commit in the workspace.'} <DocsLink to={audit ? 'audit' : 'history'} /></p>}
        </div>
        {admin && (
          <div className="segmented" role="group" aria-label="What to show">
            <button className={audit ? '' : 'active'} aria-pressed={!audit} onClick={() => go('/history')}>Changes</button>
            <button className={audit ? 'active' : ''} aria-pressed={audit} onClick={() => go('/audit')}>Audit log</button>
          </div>
        )}
      </header>
      {unknown ? <p className="muted">Loading…</p> : audit ? <Audit /> : <History open={open} file={file} />}
    </>
  )
}
