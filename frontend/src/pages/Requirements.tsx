import { useState } from 'react'
import { api } from '../api'
import { FeatureFacts } from '../components/GoodToKnow'
import { Card, ErrorBox, Led, PageSkeleton, type Tone } from '../components/ui'
import { missing, useNeeds } from '../needs'
import { useRole } from '../me'
import type { Feature } from '../types'

const GROUPS: { state: Feature['state']; title: string; tone: Tone | 'none'; about: string }[] = [
  { state: 'missing', title: 'Something is missing', tone: 'warn', about: 'You use these, but they cannot work until the missing part is there.' },
  { state: 'unknown', title: 'Could not be checked', tone: 'none', about: 'Proxmox did not answer.' },
  { state: 'partly', title: 'Works, with something left to set up', tone: 'ok', about: 'What is left is optional.' },
  { state: 'unused', title: 'Not set up', tone: 'off', about: 'Nothing waits for these. Set up what you want to use.' },
  { state: 'ready', title: 'Ready', tone: 'ok', about: 'Everything is there.' },
]

/** Every function with what it needs, so that it is clear what is still missing and what rests on what. */
export default function Requirements() {
  const { limited } = useRole()
  const known = useNeeds()
  const [asked, setAsked] = useState<Feature[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const features = asked ?? known.features
  const again = async () => {
    setBusy(true); setError(null)
    try { setAsked((await api.needs(true)).features) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  if (!features && !known.error) return <PageSkeleton title="Requirements" />
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Requirements</h1>
          <p>What each function of Proxer needs, what is still missing, and what to know before you rely on it.{!limited && <> Whether Proxer itself is ready for the first machine is under <a href="#/settings/ready">Ready to deploy?</a></>}</p>
        </div>
        <button disabled={busy} onClick={again}>{busy ? 'Checking…' : 'Check again'}</button>
      </header>
      <ErrorBox error={error ?? (features ? null : known.error)} />
      <div className="stack">
        {GROUPS.map((g) => {
          const list = (features ?? []).filter((f) => f.state === g.state)
          return list.length > 0 && (
            <Card key={g.state} title={g.title}>
              <p className="muted small">{g.about}</p>
              {list.map((f) => (
                <details key={f.id} className="need-row" open={g.state === 'missing' || undefined}>
                  <summary>
                    <Led tone={g.tone} label={g.title} />
                    <span className="grow"><strong>{f.title}</strong><span className="need-detail">{f.text}</span></span>
                    <span className="muted small">{missing(f).length > 0 ? `${missing(f).length} ${g.state === 'partly' ? 'optional' : `of ${f.needs.length} missing`}` : f.area}</span>
                  </summary>
                  <FeatureFacts f={f} />
                  <p className="small"><a href={f.href}>Open the page</a></p>
                </details>
              ))}
            </Card>
          )
        })}
      </div>
    </>
  )
}
