import { useEffect, useState } from 'react'
import { onAnswer } from './answers'
import { AI_SWITCH, api } from './api'
import type { AiState, Chat, ChatCard, ChatEntry, ChatField } from './types'

/** The page in the user guide: what the chat can do, and where its limits are. */
export const AI_DOCS = { href: 'https://github.com/Bernotese/proxer/blob/main/docs/user-guide.md#23-ai-mode-and-chat', about: 'AI mode and the chat' }

/** Whether the AI mode is on, for the side bar. It follows every answer about the switch: the card in the settings asks after it was used. */
export function useAiMode(): boolean {
  const [on, setOn] = useState(false)
  useEffect(() => {
    const off = onAnswer<AiState>(AI_SWITCH, (a) => setOn(a.enabled))
    api.aiSwitch().catch(() => {})
    return off
  }, [])
  return on
}

/** The model leaves the memory after five minutes without a question. A little sooner than that the chat has it loaded again. */
export const WARM_FOR = 4 * 60_000

/** What somebody typed on a card: only the fields that differ from what it shows. A number that is none stays a text, the server says so. */
export function changedValues(card: ChatCard, typed: Record<string, string>): Record<string, string | number> {
  const out: Record<string, string | number> = {}
  for (const f of card.fields) {
    const v = typed[f.key]
    if (!f.editable || v === undefined || v === String(f.value ?? '')) continue
    out[f.key] = f.kind === 'number' && v.trim() !== '' && Number.isFinite(Number(v)) ? Number(v) : v
  }
  return out
}

/** A value as it reads on a card. */
export function valueText(f: ChatField, value: string | number | null = f.value): string {
  if (value === null || value === '') return f.options.find((o) => o.value === '')?.label ?? '–'
  const label = f.options.find((o) => o.value === String(value))?.label ?? String(value)
  return f.unit ? `${label} ${f.unit}` : label
}

/** Whether the page has to ask again on its own, and how soon: an answer is on its way, or a run of a card is going. */
export function nextLook(chat: Pick<Chat, 'busy'> & { entries: Pick<ChatEntry, 'cards'>[] } | null): number | null {
  if (!chat) return null
  if (chat.busy) return 1000
  return chat.entries.some((e) => e.cards.some((c) => c.state === 'working' || c.state === 'running')) ? 2500 : null
}

/** The card to settle next: the first open one of the last answer that has cards. */
export function nextCard(entries: ChatEntry[]): string | undefined {
  return entries.findLast((e) => e.cards.length)?.cards.find((c) => c.state === 'open' && !c.after)?.id
}

/** What was answered to the question of the time `at`; null when it is not in the conversation any more, because somebody started over. */
export function answerTo(chat: Chat, at: number): ChatEntry[] | null {
  const from = chat.entries.findIndex((e) => e.role === 'user' && e.at === at)
  if (from < 0) return null
  const rest = chat.entries.slice(from + 1), to = rest.findIndex((e) => e.role === 'user')
  return to < 0 ? rest : rest.slice(0, to)
}

/** The longest question the chat takes. */
export const QUESTION_MAX = 2000

/**
 * Whether the search offers to ask the model for what was typed. One word is what people look things up with: it is offered only
 * when nothing was found, and somebody has to choose it. More words that match nothing are most likely meant for the model.
 */
export function offersChat(text: string, hits: number, loaded: boolean): 'no' | 'there' | 'first' {
  const words = text.trim().split(/\s+/).filter(Boolean).length
  if (!words || text.trim().length > QUESTION_MAX || (words === 1 && (hits > 0 || !loaded))) return 'no'
  return words > 1 && hits === 0 ? 'first' : 'there'
}
