import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Effect, StepInfo } from '../types'
import { workspaceModule } from '../pages/hubFixtures'
import { EffectList, StepTimeline, WhatItDoes, Words, setsUp } from './ModuleWork'

let root: Root, box: HTMLElement
const show = (x: ReactNode) => act(async () => root.render(x))
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); box = document.createElement('div'); document.body.append(box); root = createRoot(box) })
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals() })

const effect = (kind: Effect['kind'], name: string, does: string, when = '', step = 1, more: Partial<Effect> = {}): Effect => ({ kind, name, does, when, steps: [step], ...more })

describe('the words of a module', () => {
  it('marks what is set per machine and code, and shows foreign text only as text', async () => {
    await show(<Words>{'/opt/‹Stack name›/x if `a == b` <img src=x onerror=alert(1)>'}</Words>)
    expect(box.querySelector('.filled-in')?.textContent).toBe('Stack name')
    expect(box.querySelector('code')?.textContent).toBe('a == b')
    expect(box.querySelector('img')).toBeNull()
    expect(box.textContent).toContain('<img src=x')
  })

  it('lists the effects by kind, with their conditions and a way to the step', async () => {
    const onStep = vi.fn()
    await show(<EffectList onStep={onStep} ports={[{ port: 80, label: 'HTTP' }]} effects={[
      effect('package', 'nginx', 'installed'), effect('file', '/etc/x', 'written', '“Proxy” is filled in', 2, { otherwise: 'removed' }), effect('command', 'Site on', 'runs when needed', '', 3)]} />)
    expect(Array.from(box.querySelectorAll('dt')).map((x) => x.textContent)).toEqual(['Packages', 'Files', 'Commands', 'Ports'])
    expect(box.textContent).toContain('/etc/xonly if “Proxy” is filled in, otherwise removed')
    await act(async () => { box.querySelector('button')!.click() })
    expect(onStep).toHaveBeenCalledWith(3)
  })
})

describe('the line on a card', () => {
  it('names the software, not what is there to fetch it', () => {
    expect(setsUp({ effects: [effect('package', 'curl', 'installed'), effect('package', 'docker-ce', 'installed', '', 2), effect('service', 'docker', 'runs, starts at boot', '', 3), effect('user', '‹Users›', 'in the group docker', '', 4)] }))
      .toBe('Installs docker-ce · runs docker · sets up users')
  })
  it('counts what depends on a value only when nothing else is there', () => {
    const proxy = effect('file', '/etc/a', 'written', '“Proxy” is filled in')
    expect(setsUp({ effects: [proxy] })).toBe('Depending on its values: 1 file')
    expect(setsUp({ effects: [proxy, effect('package', 'agent', 'installed', 'the machine is a VM', 2)] })).toBe('Installs agent')
    expect(setsUp({ effects: [effect('package', 'grafana-enterprise', 'installed', '“Edition” is enterprise', 3, { either: true }), effect('package', 'grafana', 'installed', '“Edition” is not enterprise', 3, { either: true })] })).toBe('Installs grafana-enterprise, grafana')
    expect(setsUp({ effects: [effect('package', 'nginx', 'installed', '“Web” is on'), effect('package', 'nginx-common', 'installed', '“Web” is on')] })).toBe('Depending on its values: installs nginx, nginx-common')
    expect(setsUp({ effects: [effect('package', 'nginx', 'installed', '`inputs.url | length > 3`')] })).toBe('Depending on its values: installs nginx')
    expect(setsUp({})).toBe('')
  })
})

describe('the summary where a module is picked', () => {
  it('is there for ports alone, and not for nothing', async () => {
    await show(<WhatItDoes m={workspaceModule('a', 'A', undefined, { effects: [], ports: [{ port: 8080 }] })} />)
    expect(box.textContent).toContain('8080/tcp')
    await show(<WhatItDoes m={workspaceModule('a', 'A', undefined, { effects: [] })} />)
    expect(box.textContent).toBe('')
  })
})

describe('the steps', () => {
  const step: StepInfo = {
    kind: 'command', label: 'Site on', main: 'ln -s a b', when: 'inputs.on', loop: false, notify: ['reload'], register: '', guarded: true,
    text: 'Runs a shell command.', check: 'Skipped when the check below succeeds.', when_text: '“Site” is on', each: '', effects: [], source: null, inputs: ['on'],
    params: [{ key: 'cmd', value: 'ln -s a b', default: false }, { key: 'unless', value: 'test -L b', default: false }],
  }
  it('say the condition in words, and open to the check, the code and the inputs', async () => {
    await show(<StepTimeline steps={[step]} anchor="s" inputs={{ on: { type: 'bool', label: 'Site', help: '', default: true, options: [], required: false } }} />)
    expect(box.querySelector('summary')?.textContent).toContain('Only if “Site” is on.')
    const code = Array.from(box.querySelectorAll('figure')).map((x) => x.textContent)
    expect(code[0]).toContain('test -L b')
    expect(code[1]).toContain('ln -s a b')
    expect(box.querySelector('#s-1 .chip')?.textContent).toBe('Site')
  })
  it('without words (the short list of the API) are as they were', async () => {
    await show(<StepTimeline steps={[{ ...step, text: undefined, params: undefined, when_text: undefined }]} />)
    expect(box.querySelector('details')).toBeNull()
    expect(box.textContent).toContain('ln -s a b')
    expect(box.textContent).toContain('Only if inputs.on.')
  })
})
