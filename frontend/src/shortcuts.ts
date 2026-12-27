/** Is the user typing into a field (so a plain key is text, not a shortcut)? */
export const isTyping = (e: KeyboardEvent) =>
  e.target instanceof HTMLElement && e.target.closest('input, textarea, select, [contenteditable]') !== null

/** Is a dialog on top (a <Modal>, the search, "session expired")? It keeps the keyboard to itself. */
export const dialogOpen = () => document.querySelector('[aria-modal="true"]') !== null

/**
 * The search keys, Ctrl/Cmd+K and "/" outside a field: 'open' to open the search, 'blocked' while a
 * dialog is on top (the key is the search's, but nothing opens behind a dialog), null for any other key.
 */
export function searchKey(e: KeyboardEvent): 'open' | 'blocked' | null {
  const wanted = (e.key === 'k' && (e.metaKey || e.ctrlKey)) || (e.key === '/' && !isTyping(e))
  if (!wanted) return null
  return dialogOpen() ? 'blocked' : 'open'
}

/** The key that goes with K and Enter: the command key on a Mac, Ctrl everywhere else. */
export const MOD = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform ?? '') ? '⌘' : 'Ctrl'
