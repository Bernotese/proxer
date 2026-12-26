import { useEffect, useState } from 'react'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { NotificationsCard } from '../components/NotificationsCard'
import { SettingsSave } from '../components/SettingsSave'
import { Card, ErrorBox, Field, FormArea } from '../components/ui'
import { useRole } from '../me'
import { useSettingsDraft } from '../settingsDraft'
import type { JobDef, Settings } from '../types'

/** Where Proxer reports by itself: the channels, and from which severity on a vulnerability is told. */
export default function Notifications() {
  const draft = useSettingsDraft()
  const { limited } = useRole()
  const { s, set, admin, error } = draft
  const [hooks, setHooks] = useState<{ name: string; description: string }[]>([])
  const loadHooks = () => api.webhooks().then(setHooks).catch(() => {})
  const [jobs, setJobs] = useState<JobDef[] | null>(null)
  useEffect(() => { loadHooks(); api.jobDefs().then((r) => setJobs(r.jobs.map((j) => j.job))).catch(() => {}) }, [])
  return (
    <>
      <header className="page-head">
        <div><h1>Notifications</h1><p>Where Proxer reports problems and news by itself. Messages hold names, a status and a link, never log output. What it checks by itself is under <a href="#/checks">Checks</a>. Saving makes a commit.</p></div>
        <SettingsSave draft={draft} />
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['notifications']} />
      {s && <div className="stack">
        <NotificationsCard channels={s.notifications} hooks={hooks.map((h) => h.name)} jobs={limited ? null : jobs /* a limited account does not see every job */} publicUrl={s.public_url} admin={admin} onHook={loadHooks} onChange={(notifications) => set({ notifications })} />
        <Card id="s-alerts" title="New vulnerabilities">
          <FormArea readOnly={!admin}><div className="form">
            <p className="muted small">Channels with the event <strong>New vulnerabilities</strong> are told what a check found that the last one did not have. How often Proxer checks is set under <a href="#/checks">Checks</a>.</p>
            <div className="row gap">
              <Field label="Tell from severity">
                <select value={s.alerts.min_severity} onChange={(e) => set({ alerts: { ...s.alerts, min_severity: e.target.value as Settings['alerts']['min_severity'] } })}>
                  <option value="critical">critical only</option>
                  <option value="high">high and critical</option>
                  <option value="medium">medium and worse</option>
                  <option value="low">low and worse</option>
                </select>
              </Field>
            </div>
            {s.alerts.discord_webhook_secret && <p className="warn-text small">New vulnerabilities also go to the Discord webhook <code>{s.alerts.discord_webhook_secret}</code>, set in the old way (<code>alerts.discord_webhook_secret</code>). It becomes a channel at the next start of Proxer. <button type="button" className="small" onClick={() => set({ alerts: { min_severity: s.alerts.min_severity } })}>Remove it</button></p>}
          </div></FormArea>
        </Card>
      </div>}
    </>
  )
}
