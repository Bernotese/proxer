import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import DocsLink from './DocsLink'
import { Modal } from './ui'

let root: Root, host: HTMLDivElement
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); host = document.createElement('div'); document.body.append(host); root = createRoot(host) })
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })

const beside = () => act(async () => { document.querySelector('.modal-backdrop')!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true })) })

it('a click beside a dialog closes it, but not once something was entered in it', async () => {
  const close = vi.fn()
  await act(async () => root.render(<Modal title="Group" onClose={close}><input aria-label="Name" /></Modal>))
  const input = document.querySelector<HTMLInputElement>('input[aria-label="Name"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'web')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await beside()
  expect(close).not.toHaveBeenCalled()
  await act(async () => { document.querySelector<HTMLButtonElement>('button[aria-label="Close"]')!.click() })
  expect(close).toHaveBeenCalledTimes(1)
})

it('a click beside an untouched dialog closes it', async () => {
  const close = vi.fn()
  await act(async () => root.render(<Modal title="Group" onClose={close}><p>Text</p></Modal>))
  await beside()
  expect(close).toHaveBeenCalledTimes(1)
})

it('a dialog starts in its first field, not on a link to the documentation above it', async () => {
  await act(async () => root.render(<Modal title="Setup" onClose={() => {}}><p>Text <DocsLink to="setup" /></p><input aria-label="Name" /></Modal>))
  expect(document.activeElement?.getAttribute('aria-label')).toBe('Name')
})
