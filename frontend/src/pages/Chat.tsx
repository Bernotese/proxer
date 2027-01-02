import { useCallback, useEffect, useRef, useState } from 'react'
import { AI_DOCS, nextCard, QUESTION_MAX, WARM_FOR } from '../aiMode'
import { seen } from '../answers'
import { api } from '../api'
import { ChatEntry } from '../components/ChatEntry'
import DocsLink from '../components/DocsLink'
import { Icon } from '../components/icons'
import { Empty, ErrorBox, Led, PageSkeleton } from '../components/ui'
import { useConversation } from '../conversation'
import { useRole } from '../me'
import { go } from '../router'
import type { AiState } from '../types'

const EXAMPLES = ['Is everything all right?', 'Which updates are open?', 'Create a container with 2 GB of memory', 'How do I restore a backup?']

/** The chat with the small model of the AI mode. It answers questions, and what it wants to change is a card that waits here. */
export default function Chat() {
  const { admin, writes } = useRole()
  const [ai, setAi] = useState<AiState | null>(() => seen('/api/ai'))
  const { chat, error, setError, acting, send, act } = useConversation(true)
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const end = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLTextAreaElement>(null)

  const loadAi = useCallback(() => api.ai().then(setAi).catch((e) => setError((e as Error).message)), [setError])
  useEffect(() => { void loadAi() }, [loadAi])
  // it is set up, or it does not answer: look again until it does
  const waits = !!ai && ai.state !== 'ready' && ai.state !== 'off'
  useEffect(() => {
    if (!waits) return
    const t = window.setInterval(loadAi, 5000)
    return () => window.clearInterval(t)
  }, [waits, loadAi])
  // the model is loaded while the person still types. Whether that works nobody has to know: the question says so
  const warmed = useRef(-Infinity), ready = ai?.state === 'ready'
  const warm = useCallback(() => {
    if (!ready || Date.now() - warmed.current < WARM_FOR) return
    warmed.current = Date.now()
    api.chatWarm().catch(() => {})
  }, [ready])
  useEffect(warm, [warm])

  // what was said last is in sight
  const count = chat?.entries.length ?? 0, busy = !!chat?.busy
  useEffect(() => { if (count) end.current?.scrollIntoView?.({ block: 'end' }) }, [count, busy])
  useEffect(() => {
    const el = box.current
    if (el) { el.style.height = 'auto'; el.style.height = `${Math.min(el.scrollHeight + 2, 200)}px` }
  }, [text])

  const say = async (what: string) => {
    if (!what.trim() || busy || acting.current) return
    setSending(true); setError(null); setText(''); warmed.current = Date.now()
    try { await send(() => api.chatSay(what.trim())) } catch (e) {
      setError((e as Error).message)
      setText((now) => now || what)
    } finally { setSending(false) }
    box.current?.focus()
  }
  const startOver = async () => {
    setError(null)
    try { await send(api.chatNew); box.current?.focus() } catch (e) { setError((e as Error).message) }
  }

  if (!ai) return error ? <ErrorBox error={error} /> : <PageSkeleton title="Chat" />
  if (!ai.enabled) return (
    <Empty title="The AI mode is off" action={admin ? <button className="primary" onClick={() => go('/settings/ai')}>Open the settings</button> : undefined}>
      {admin ? 'Switch it on to ask questions about your machines and to change them in your own words.' : 'An admin can switch it on in the settings.'}
    </Empty>
  )
  const next = nextCard(chat?.entries ?? [])
  return (
    <div className="chat">
      <div className="page-head">
        <div><h1>Chat</h1><p>Ask about your machines, or say what to change. Nothing changes before you confirm it. <DocsLink {...AI_DOCS} /></p></div>
        {count > 0 && <div><button onClick={startOver} disabled={busy || sending}>New chat</button></div>}
      </div>
      <Wait ai={ai} admin={admin} />
      <div className="chat-log" role="log" aria-label="Conversation">
        {chat?.entries.map((e, i) => <ChatEntry key={`${e.at}-${i}`} e={e} readOnly={!writes} next={next} act={act} />)}
        {busy && <p className="chat-busy" role="status"><Led tone="busy" /> {chat!.busy}…</p>}
      </div>
      {count === 0 && chat && <div className="chat-start">
        {EXAMPLES.map((x) => <button key={x} disabled={sending} onClick={() => say(x)}>{x}</button>)}
      </div>}
      <ErrorBox error={error} />
      <form className="chat-ask" onSubmit={(e) => { e.preventDefault(); void say(text) }}>
        <textarea ref={box} rows={1} maxLength={QUESTION_MAX} value={text} aria-label="Your question" placeholder="Ask, or say what to change"
          onFocus={warm} onChange={(e) => { warm(); setText(e.target.value) }}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void say(text) } }} />
        <button type="submit" disabled={busy || sending || !text.trim()} aria-label="Send" title="Send (Enter)"><Icon name="up" size={18} /></button>
      </form>
      <div ref={end} className="chat-end" />
    </div>
  )
}

/** Why there is no answer yet: the model is being set up, or it does not answer. */
function Wait({ ai, admin }: { ai: AiState; admin: boolean }) {
  if (ai.state === 'starting') return <p className="status-line"><Led tone="busy" /> The model is being set up. {ai.step || 'That takes a few minutes.'}</p>
  if (ai.state !== 'failed') return null
  return <p className="status-line"><Led tone="bad" /> <span>{ai.error}{admin && <> · <a href="#/settings/ai">Settings</a></>}</span></p>
}
