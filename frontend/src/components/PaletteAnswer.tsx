import { useEffect, useState } from 'react'
import { nextCard } from '../aiMode'
import type { useConversation } from '../conversation'
import type { ChatEntry as Entry } from '../types'
import { ChatEntry } from './ChatEntry'
import type { Asked } from './CommandPalette'
import { ErrorBox, Led } from './ui'

const SLOW = 5  // seconds; a model that is loaded is mostly done by then

/** The answer to what was asked in the search, with the cards of the chat. Nothing is lost when the search is closed: the chat has it too. */
export default function PaletteAnswer({ asked, answer, talk, readOnly, onActed, onClose }: {
  asked: Asked
  /** undefined: it is on its way; null: it is not in the conversation any more */
  answer: Entry[] | null | undefined
  talk: ReturnType<typeof useConversation>; readOnly: boolean; onClose: () => void
  /** a card was answered: its button is gone, and the focus with it */
  onActed: () => void
}) {
  const said = answer ?? []
  const act: typeof talk.act = async (...a) => { const left = await talk.act(...a); if (left) onClose(); else onActed(); return left }
  // a link to another page leaves the search; one that opens a new tab does not
  const follow = (e: React.MouseEvent) => {
    const a = (e.target as Element).closest('a')
    if (a?.getAttribute('href')?.startsWith('#') && !e.ctrlKey && !e.metaKey && !e.shiftKey) onClose()
  }
  return (
    <div className="chat-answer" onClick={follow} role="log" aria-label="Answer">
      {answer !== null && !said.length && <Busy since={asked.since} what={asked.waits ? 'Finishes your last question first' : talk.chat?.busy || 'Thinks'} waits={asked.waits} />}
      {said.map((e, i) => <ChatEntry key={`${e.at}-${i}`} e={e} readOnly={readOnly} next={nextCard(said)} act={act} />)}
      {answer === null && <p>The chat was started over, and this answer went with it.</p>}
      <ErrorBox error={talk.error} />
      {said.length > 0 && <p className="muted small">Also in the <a href="#/chat">chat</a>. Type to search or ask again.</p>}
    </div>
  )
}

/** What the model does and for how long already, so that loading it does not look like nothing happens. */
function Busy({ since, what, waits }: { since: number; what: string; waits: boolean }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(t) }, [])
  const s = Math.max(0, Math.round((now - since) / 1000))
  return <div>
    <p className="chat-busy" role="status"><Led tone="busy" /> {what}…<span aria-hidden="true">{s > 1 ? `${s} s` : ''}</span></p>
    {!waits && s >= SLOW && <p className="muted small">After a pause the model is loaded into memory first. That can take half a minute. You can close this: the answer is then in the <a href="#/chat">chat</a>.</p>}
  </div>
}
