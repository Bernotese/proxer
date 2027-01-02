import { useCallback, useEffect, useRef, useState } from 'react'
import { nextLook } from './aiMode'
import { onAnswer, seen } from './answers'
import { api, ApiError } from './api'
import { go } from './router'
import type { Chat, ChatCard } from './types'

const CHAT = '/api/ai/chat'

/**
 * The own conversation with the model, for the page Chat and for the search. Both show the same one: what is asked in the
 * search stands in the chat too. It is asked again on its own while an answer is on its way or a run of a card goes.
 * `start`: load what is there already.
 */
export function useConversation(start: boolean) {
  const [chat, setChat] = useState<Chat | null>(() => start ? seen(CHAT) : null)
  const [error, setError] = useState<string | null>(null)
  const acting = useRef(0)  // what was sent and is not answered yet; known at once, so two quick Enter are one question

  // an answer that was asked for before another one is old, and what the person did counts more than a look
  const turn = useRef(0)
  const take = useCallback(async (ask: () => Promise<Chat>) => {
    const mine = ++turn.current, got = await ask()
    if (mine === turn.current) setChat(got)
    return got
  }, [])
  // while something is sent nobody looks: that answer would be newer and may not know of it yet
  const send = useCallback(async (ask: () => Promise<Chat>) => { acting.current++; try { return await take(ask) } finally { acting.current-- } }, [take])
  const load = useCallback(() => take(api.chat).then(() => {}, (e) => { if (!(e instanceof ApiError && e.status === 409)) setError((e as Error).message) }), [take])
  useEffect(() => { if (start) void load() }, [start, load])
  // the search can be open above the chat: what one of them hears, the other one shows
  useEffect(() => onAnswer<Chat>(CHAT, (c) => { if (!acting.current) setChat((old) => old || start ? c : old) }), [start])
  const soon = nextLook(chat)
  useEffect(() => {
    if (soon === null) return
    const t = window.setInterval(() => { if (!document.hidden && !acting.current) void load() }, soon)
    return () => window.clearInterval(t)
  }, [soon, load])

  /** One of the three answers to a card. True when it leads to another page. */
  const act = async (what: 'confirm' | 'form' | 'dismiss', card: ChatCard, values: Record<string, string | number>, name: string): Promise<boolean> => {
    setError(null)
    try {
      if (what === 'form') { go((await api.chatForm(card.id, values)).href.replace(/^#/, '')); return true }
      await send(() => what === 'confirm' ? api.chatConfirm(card.id, values, name) : api.chatDismiss(card.id))
    } catch (e) { setError((e as Error).message); void load() }
    return false
  }
  return { chat, error, setError, acting, send, load, act }
}
