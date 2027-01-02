export async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    // http:// is not a secure context, so the clipboard API may be missing: fall back to a selection.
    const before = document.activeElement as HTMLElement | null
    const ta = document.createElement('textarea')
    ta.value = text
    document.body.appendChild(ta)
    ta.select()
    const done = document.execCommand('copy')
    ta.remove()
    before?.focus()  // or the next Tab starts at the top of the page
    if (!done) throw new Error('The browser does not let Proxer copy. Select the text and copy it yourself.')
  }
}
