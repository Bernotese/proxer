import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { AI_DOCS, nextLook, WARM_FOR } from '../aiMode'
import { seen } from '../answers'
import { api, ApiError } from '../api'
import { ChatCard } from '../components/ChatCard'
import DocsLink from '../components/DocsLink'
import { Icon } from '../components/icons'
import { Empty, ErrorBox, Led, PageSkeleton } from '../components/ui'
import { useRole } from '../me'
import { go } from '../router'
import type { AiState, Chat as Chat_, ChatCard as Card_, ChatCell, ChatEntry, ChatTable } from '../types'

const MAX = 2000
const EXAMPLES = ['Is everything all right?', 'Which updates are open?', 'Create a container with 2 GB of memory', 'How do I restore a backup?']

/** The chat with the small model of the AI mode. It answers questions, and what it wants to change is a card that waits here. */
export default function Chat() {
  const { admin, writes } = useRole()
  const [ai, setAi] = useState<AiState | null>(() => seen('/api/ai'))
  const [chat, setChat] = useState<Chat_ | null>(() => seen('/api/ai/chat'))
  const [error, setError] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const acting = useRef(0)  // what was sent and is not answered yet; known at once, so two quick Enter are one question
  const end = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLTextAreaElement>(null)

  // an answer that was asked for before another one is old, and what the person did counts more than a look
  const turn = useRef(0)
  const take = useCallback(async (ask: () => Promise<Chat_>) => {
    const mine = ++turn.current, got = await ask()
    if (mine === turn.current) setChat(got)
  }, [])
  // while something is sent nobody looks: that answer would be newer and may not know of it yet
  const send = async (ask: () => Promise<Chat_>) => { acting.current++; try { await take(ask) } finally { acting.current-- } }
  const load = useCallback(() => take(api.chat).catch((e) => { if (!(e instanceof ApiError && e.status === 409)) setError((e as Error).message) }), [take])
  const loadAi = useCallback(() => api.ai().then(setAi).catch((e) => setError((e as Error).message)), [])
  useEffect(() => { void load(); void loadAi() }, [load, loadAi])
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
  const soon = nextLook(chat)
  useEffect(() => {
    if (soon === null) return
    const t = window.setInterval(() => { if (!document.hidden && !acting.current) void load() }, soon)
    return () => window.clearInterval(t)
  }, [soon, load])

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
  const act = async (what: 'confirm' | 'form' | 'dismiss', card: Card_, values: Record<string, string | number>, name: string) => {
    setError(null)
    try {
      if (what === 'form') go((await api.chatForm(card.id, values)).href.replace(/^#/, ''))
      else await send(() => what === 'confirm' ? api.chatConfirm(card.id, values, name) : api.chatDismiss(card.id))
    } catch (e) { setError((e as Error).message); void load() }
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
  const next = chat?.entries.findLast((e) => e.cards.length)?.cards.find((c) => c.state === 'open' && !c.after)?.id
  return (
    <div className="chat">
      <div className="page-head">
        <div><h1>Chat</h1><p>Ask about your machines, or say what to change. Nothing changes before you confirm it. <DocsLink {...AI_DOCS} /></p></div>
        {count > 0 && <div><button onClick={startOver} disabled={busy || sending}>New chat</button></div>}
      </div>
      <Wait ai={ai} admin={admin} />
      <div className="chat-log" role="log" aria-label="Conversation">
        {chat?.entries.map((e, i) => <Entry key={`${e.at}-${i}`} e={e} readOnly={!writes} next={next} act={act} />)}
        {busy && <p className="chat-busy" role="status"><Led tone="busy" /> {chat!.busy}…</p>}
      </div>
      {count === 0 && chat && <div className="chat-start">
        {EXAMPLES.map((x) => <button key={x} disabled={sending} onClick={() => say(x)}>{x}</button>)}
      </div>}
      <ErrorBox error={error} />
      <form className="chat-ask" onSubmit={(e) => { e.preventDefault(); void say(text) }}>
        <textarea ref={box} rows={1} maxLength={MAX} value={text} aria-label="Your question" placeholder="Ask, or say what to change"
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

function Entry({ e, readOnly, next, act }: { e: ChatEntry; readOnly: boolean; next?: string; act: Parameters<typeof ChatCard>[0]['act'] }) {
  if (e.role === 'user') return <p className="chat-you"><span className="sr-only">You: </span>{e.text}</p>
  if (e.role === 'error') return <ErrorBox error={e.text} />
  return (
    <div className="chat-answer">
      {e.text && <p>{e.text.split(/\*\*(.+?)\*\*/g).map((t, i) => i % 2 ? <strong key={i}>{t}</strong> : t)}</p>}
      {e.cards.map((c) => <ChatCard key={c.id} card={c} readOnly={readOnly} first={c.id === next} act={act} />)}
      {e.tables?.map((t) => <Table key={t.title} t={t} />)}
      {!!e.docs?.length && <section className="card chat-table">
        <header className="card-head"><h2>From the user guide</h2></header>
        {e.docs.map((d) => <div key={d.href} className="chat-doc"><a href={d.href} target="_blank" rel="noreferrer">{d.title} <Icon name="external" size={12} /></a><p className="muted small">{d.text}</p></div>)}
      </section>}
    </div>
  )
}

const Cell = ({ c }: { c: ChatCell }) => c === null ? null : typeof c === 'object' ? <a href={c.href}>{c.text}</a> : <>{c}</>

/** The list an answer is about, straight from Proxer: no number in it went through the model. */
function Table({ t }: { t: ChatTable }) {
  return (
    <section className="card chat-table">
      <header className="card-head"><h2>{t.href ? <a href={t.href}>{t.title}</a> : t.title}</h2></header>
      {t.rows.length > 0 && (t.columns.length === 0
        ? <dl className="facts">{t.rows.map((r, i) => <Fragment key={i}><dt><Cell c={r[0]} /></dt><dd><Cell c={r[1]} /></dd></Fragment>)}</dl>
        : <div className="table-wrap"><table className="table"><thead><tr>{t.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>{t.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}><Cell c={c} /></td>)}</tr>)}</tbody></table></div>)}
      {t.note && <p className="muted small">{t.note}</p>}
    </section>
  )
}
