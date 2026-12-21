import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { usageQuestion } from '../usage'
import UsageCard from './UsageCard'

const usage = vi.hoisted(() => vi.fn())
vi.mock('../api', () => ({ api: { usage } }))
let root: Root
let box: HTMLElement
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  usage.mockReset()
  box = document.body.appendChild(document.createElement('div'))
  root = createRoot(box)
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

const ref = (kind: string, id: string, how: string[] = [], missing = false) => ({ kind, id, how, missing })

it('links what is there and marks what is not', async () => {
  usage.mockResolvedValue({
    used_by: [ref('job', 'nightly', ['tag web'])],
    uses: [ref('host', 'pi'), ref('vm', 'gone', [], true), ref('secret', 'apps/key'), ref('module', 'docker')],
  })
  await act(async () => root.render(<UsageCard kind="job" id="x" skip={['module']} />))
  expect([...box.querySelectorAll('a')].map((a) => [a.textContent, a.getAttribute('href')])).toEqual([
    ['job nightly · tag web', '#/jobs/def/nightly'], ['machine pi', '#/hosts/pi'], ['secret apps/key', '#/secrets/apps/key'],
  ])
  expect(box.querySelector('.conflict')?.textContent).toBe('machine gone · not found')
  expect(box.textContent).not.toContain('docker')
})

it('names what still uses something before it is removed', async () => {
  usage.mockResolvedValue({ used_by: [ref('job', 'nightly', ['tag web']), ref('integration', 'proxy')], uses: [] })
  expect(await usageQuestion('machine', 'test01')).toBe('\n\nStill used by:\n- job nightly (tag web)\n- connection proxy')
  usage.mockRejectedValue(new Error('no'))
  expect(await usageQuestion('machine', 'test01')).toBe('')
})
