import { useEffect, useState } from 'react'
import { api } from '../api'
import GoodToKnow from '../components/GoodToKnow'
import { NotificationsCard } from '../components/NotificationsCard'
import { SettingsSave } from '../components/SettingsSave'
import { Card, ErrorBox, Field, FormArea } from '../components/ui'
import { WebhookPicker } from '../components/WebhookPicker'
import { useSettingsDraft } from '../settingsDraft'
import type { Settings } from '../types'

/** What Proxer reports by itself: the channels, and the checks that look for something to report. */
export default function Notifications() {
  const draft = useSettingsDraft()
  const { s, set, admin, error } = draft
  const [hooks, setHooks] = useState<{ name: string; description: string }[]>([])
  const loadHooks = () => api.webhooks().then(setHooks).catch(() => {})
  useEffect(() => { loadHooks() }, [])
  return (
    <>
      <header className="page-head">
        <div><h1>Notifications</h1><p>Where Proxer reports problems and news by itself. Messages hold names, a status and a link, never log output. Saving makes a commit.</p></div>
        <SettingsSave draft={draft} />
      </header>
      <ErrorBox error={error} />
      <GoodToKnow ids={['notifications']} />
      {s && <div className="stack">
        <NotificationsCard channels={s.notifications} hooks={hooks.map((h) => h.name)} publicUrl={s.public_url} admin={admin} onHook={loadHooks} onChange={(notifications) => set({ notifications })} />
        <Card id="s-alerts" title="Checks and alerts">
          <FormArea readOnly={!admin}><div className="form">
            <p className="muted small">Proxer can check every running machine for pending updates and known vulnerabilities by itself, and tell you on Discord when a check finds something the last one did not.</p>
            <div className="row gap">
              <Field label="Check updates and vulnerabilities" hint="Runs as an updates job; shown under Schedules">
                <select value={s.updates_interval_hours} onChange={(e) => set({ updates_interval_hours: Number(e.target.value) })}>
                  {[...new Set([0, 1, 6, 12, 24, 48, 168, s.updates_interval_hours])].sort((a, b) => a - b).map((h) =>
                    <option key={h} value={h}>{h === 0 ? 'only by hand or in a job' : h === 24 ? 'every day' : h === 168 ? 'every week' : `every ${h} h`}</option>)}
                </select>
              </Field>
            </div>
            <WebhookPicker kind="discord" label="Discord webhook for new findings" empty="no alerts" hint="Only for this. A channel above can report new findings too." suggest="alerts"
              value={s.alerts.discord_webhook_secret ?? ''} hooks={hooks.map((h) => h.name)} onStored={loadHooks} onChange={(name) => set({ alerts: { ...s.alerts, discord_webhook_secret: name || null } })} />
            <div className="row gap">
              <Field label="Alert from severity">
                <select value={s.alerts.min_severity} onChange={(e) => set({ alerts: { ...s.alerts, min_severity: e.target.value as Settings['alerts']['min_severity'] } })}>
                  <option value="critical">critical only</option>
                  <option value="high">high and critical</option>
                  <option value="medium">medium and worse</option>
                  <option value="low">low and worse</option>
                </select>
              </Field>
              <Field label="Mention" hint="@here, @everyone, <@user id> or <@&role id>"><input value={s.alerts.mention ?? ''} placeholder="nobody" onChange={(e) => set({ alerts: { ...s.alerts, mention: e.target.value || null } })} /></Field>
            </div>
          </div></FormArea>
        </Card>
      </div>}
    </>
  )
}
