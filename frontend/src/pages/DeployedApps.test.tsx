import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { Deployed, DeployedApp } from '../types'
import { DeployedApps } from './DeployedApps'

const NOW = Date.now() / 1000
const app = (over: Partial<DeployedApp> = {}): DeployedApp => ({
  id: 'x:prod', name: 'demo', group: 'prod', description: 'A small list', icon: '', url: 'https://demo.lab.example', manage_url: 'https://deployz.lab.example/ui/apps/demo',
  status: 'running', message: '', version: 'v1.1.0', update: null, host: '', state: { state: 'ok', text: 'running' },
  deployment: { status: 'succeeded', version: 'v1.1.0', started: NOW - 130, finished: NOW - 120 }, ...over,
})
let host: HTMLElement, root: Root
const show = (deployed: Deployed | null, enabled = true) => act(async () => root.render(<DeployedApps d={{ name: '', label: 'deployz', enabled, deployed }} />))
const got = (items: DeployedApp[], message: string | null = null): Deployed => ({ checked: NOW, version: '0.2.0', message, items })

describe('the apps of deployz', () => {
  beforeEach(() => { host = document.body.appendChild(document.createElement('div')); root = createRoot(host) })
  afterEach(async () => { await act(async () => root.unmount()); host.remove() })

  it('show state, version and the way to both pages', async () => {
    await show(got([app(), app({ id: 'x:dev', name: 'demo (dev)', group: 'dev', url: '', state: { state: 'bad', text: 'does not run', detail: 'exited' }, deployment: { status: 'failed', version: 'v2', started: NOW - 60, finished: null } })]))
    const [one, two] = [...host.querySelectorAll('tbody tr')]
    expect([...one.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual(['https://demo.lab.example', 'https://deployz.lab.example/ui/apps/demo'])
    expect(one.textContent).toContain('v1.1.0')
    expect(one.textContent).not.toContain('ready')
    expect(two.textContent).toContain('does not run')
    expect(two.textContent).toContain('exited')
    expect(two.textContent).toContain('failed v2')
    expect(two.querySelectorAll('a').length).toBe(1)
  })

  it('name a newer version that is ready, and what deployz says about itself', async () => {
    await show(got([app({ update: 'v1.2.0' }), app({ id: 'y:prod', update: true })], 'The test runner is not ready.'))
    expect(host.textContent).toContain('v1.2.0 ready')
    expect(host.textContent).toContain('a newer one ready')
    expect(host.textContent).toContain('deployz says: The test runner is not ready.')
  })

  it('say when there is nothing to show', async () => {
    await show(null)
    expect(host.textContent).toContain('not read them yet')
    await show(null, false)
    expect(host.textContent).toBe('')
    await show(got([]))
    expect(host.textContent).toContain('shows none to this token')
  })
})
