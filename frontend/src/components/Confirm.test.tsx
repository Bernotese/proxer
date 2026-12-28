import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ask, blocks, ConfirmHost, forgetQuestion, parts } from './Confirm'

let root: Root, host: HTMLDivElement
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals() })

const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')
const press = (text: string) => act(async () => { [...dialog()!.querySelectorAll('button')].find((b) => b.textContent === text)!.click() })

it('splits a question into its heading and the rest', () => {
  expect(parts('Remove web01? It stays on Proxmox.')).toEqual({ title: 'Remove web01?', body: 'It stays on Proxmox.' })
  expect(parts('Forget the key of nas?\n\nDo this after a reinstall.')).toEqual({ title: 'Forget the key of nas?', body: 'Do this after a reinstall.' })
  expect(parts('Restart')).toEqual({ title: 'Restart', body: '' })
})

it('keeps an indented line with the item above it', () => {
  expect(blocks('• old01 (#101)\n   deleted with it: scsi0\n• old02\n\nThis cannot be undone.')).toEqual([
    { lead: '', items: [{ text: 'old01 (#101)', more: ['deleted with it: scsi0'] }, { text: 'old02', more: [] }] },
    { lead: 'This cannot be undone.', items: [] },
  ])
})

it('asks in a dialog with the action as its button, names who uses it, and answers', async () => {
  await act(async () => root.render(<ConfirmHost />))
  let answer: boolean | undefined
  await act(async () => { void ask('Delete the secret "apps/db"? Modules that use it will fail.\n\nA run does this:\n- stop it\n- delete it', { action: 'Delete', danger: true, usedBy: ['vm web01'] }).then((a) => { answer = a }) })
  expect(dialog()!.querySelector('h2')!.textContent).toBe('Delete the secret "apps/db"?')
  expect([...dialog()!.querySelectorAll('li')].map((li) => li.textContent)).toEqual(['stop it', 'delete it', 'vm web01'])
  expect(dialog()!.querySelector('button.danger')!.textContent).toBe('Delete')
  await press('Delete')
  expect(answer).toBe(true)
  expect(dialog()).toBeNull()
  await act(async () => { void ask('Restart Proxer now?', { action: 'Restart' }).then((a) => { answer = a }) })
  await press('Cancel')
  expect(answer).toBe(false)
})

it('wants the name typed before data on Proxmox is lost', async () => {
  await act(async () => root.render(<ConfirmHost />))
  let answer: boolean | undefined
  await act(async () => { void ask('Destroy this machine?\n\n• old01 (#101)', { action: 'Destroy', danger: true, typed: 'old01' }).then((a) => { answer = a }) })
  const go = () => dialog()!.querySelector<HTMLButtonElement>('button[type="submit"]')!
  expect(go().disabled).toBe(true)
  const input = dialog()!.querySelector('input')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'old01')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(go().disabled).toBe(false)
  await act(async () => go().click())
  expect(answer).toBe(true)
})

it('falls back to the question of the browser where no dialog layer is mounted', async () => {
  const seen: string[] = []
  vi.stubGlobal('confirm', (q: string) => { seen.push(q); return true })
  expect(await ask('Remove x?', { action: 'Remove', usedBy: ['job nightly'] })).toBe(true)
  expect(seen).toEqual(['Remove x?\n\nStill used by:\n- job nightly'])
})

it('ends the heading at the end of a sentence, and takes one that is given', async () => {
  expect(parts('Remove the record a=b?c of web01? It stays.')).toEqual({ title: 'Remove the record a=b?c of web01?', body: 'It stays.' })
  expect(blocks('- one\n   - not an item of its own')).toEqual([{ lead: '', items: [{ text: 'one', more: ['- not an item of its own'] }] }])
  await act(async () => root.render(<ConfirmHost />))
  await act(async () => { void ask('A long statement. Then the question?', { action: 'Save anyway', title: 'Save it?' }) })
  expect(dialog()!.querySelector('h2')!.textContent).toBe('Save it?')
  expect(dialog()!.querySelector('.confirm-text')!.textContent).toContain('A long statement. Then the question?')
})

it('stays when the page is clicked beside it, lands on Cancel when something is lost, and is read with its text', async () => {
  await act(async () => root.render(<ConfirmHost />))
  let answer: boolean | undefined
  await act(async () => { void ask('Remove web01? It stays on Proxmox.', { action: 'Remove', danger: true }).then((a) => { answer = a }) })
  await act(async () => { document.querySelector('.modal-backdrop')!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true })) })
  expect(dialog()).not.toBeNull()
  expect(document.activeElement!.textContent).toBe('Cancel')
  expect(document.getElementById(dialog()!.getAttribute('aria-describedby')!)!.textContent).toContain('It stays on Proxmox.')
  await press('Remove')
  expect(answer).toBe(true)
  await act(async () => { void ask('Restart Proxer?', { action: 'Restart' }) })
  expect(document.activeElement!.textContent).toBe('Restart')
})

it('answers no when another question takes its place, when the page changes and when the layer goes', async () => {
  await act(async () => root.render(<ConfirmHost />))
  const answers: boolean[] = []
  await act(async () => { void ask('First?').then((a) => answers.push(a)) })
  await act(async () => { void ask('Second?').then((a) => answers.push(a)) })
  expect(answers).toEqual([false])
  expect(dialog()!.querySelector('h2')!.textContent).toBe('Second?')
  await act(async () => { window.dispatchEvent(new Event('hashchange')) })
  expect(answers).toEqual([false, false])
  expect(dialog()).toBeNull()
  await act(async () => { void ask('After the session ended?').then((a) => answers.push(a)) })
  await act(async () => { forgetQuestion() })
  expect(answers.splice(2)).toEqual([false])
  expect(dialog()).toBeNull()
  await act(async () => { void ask('Third?').then((a) => answers.push(a)) })
  await act(async () => root.render(<div />))
  expect(answers).toEqual([false, false, false])
})
