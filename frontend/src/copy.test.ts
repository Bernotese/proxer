import { afterEach, describe, expect, it, vi } from 'vitest'
import { copyText } from './copy'

describe('copyText without the clipboard of the browser (http://)', () => {
  afterEach(() => { vi.unstubAllGlobals(); document.body.replaceChildren() })
  const http = (works: boolean) => {
    vi.stubGlobal('navigator', {})
    const seen: string[] = []
    document.execCommand = vi.fn(() => { seen.push((document.activeElement as HTMLTextAreaElement).value); return works })
    return seen
  }

  it('copies through a selection, and the focus goes back', async () => {
    const button = document.body.appendChild(document.createElement('button'))
    button.focus()
    const seen = http(true)
    HTMLTextAreaElement.prototype.select = function () { this.focus() }
    await copyText('line one\nline two')
    expect(seen).toEqual(['line one\nline two'])
    expect(document.activeElement).toBe(button)
    expect(document.querySelector('textarea')).toBeNull()
  })

  it('does not say it worked when it did not', async () => {
    http(false)
    await expect(copyText('x')).rejects.toThrow('copy it yourself')
  })
})
