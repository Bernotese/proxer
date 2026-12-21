import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import Login from '../pages/Login'
import { LoginProvider } from './LoginProvider'

const calls = vi.hoisted(() => ({ oidc: vi.fn(), save: vi.fn(), test: vi.fn() }))
vi.mock('../api', () => ({ api: { oidc: calls.oidc, saveOidc: calls.save, testOidc: calls.test }, ApiError: class extends Error {} }))
let root: Root
let box: HTMLElement
const button = (text: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === text)!

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.clearAllMocks()
  box = document.createElement('div')
  box.id = 'overlays'
  document.body.append(box)
  root = createRoot(box.appendChild(document.createElement('div')))
})
afterEach(async () => { await act(async () => root.unmount()); box.remove(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

it('offers the provider on the login page only when there is one, and says why it failed', async () => {
  await act(async () => root.render(<Login configured onLogin={() => {}} />))
  expect(box.querySelector('a')).toBeNull()
  await act(async () => root.unmount())
  root = createRoot(box.appendChild(document.createElement('div')))
  window.history.replaceState(null, '', '/?login=no_role#/jobs')
  await act(async () => root.render(<Login configured sso="Example" onLogin={() => {}} />))
  expect(box.querySelector('a')?.getAttribute('href')).toBe('/api/auth/oidc/login')
  expect(box.textContent).toContain('None of your groups')
  expect(window.location.search + window.location.hash).toBe('#/jobs')
})

it('keeps the stored secret: an empty field is not sent', async () => {
  const config = { enabled: true, name: 'Example', issuer: 'https://auth.example.com', client_id: 'proxer', public_url: 'https://proxer.example.com', scopes: ['openid'], groups_claim: 'groups', roles: { admin: ['infra'] }, session_hours: 12, ca: null }
  calls.oidc.mockResolvedValue({ config, secret_set: true, redirect_uri: 'https://proxer.example.com/api/auth/oidc/callback' })
  calls.save.mockResolvedValue({ config, secret_set: true })
  calls.test.mockResolvedValue({ ok: false, detail: 'HTTP 404' })
  const changed = vi.fn()
  await act(async () => root.render(<LoginProvider onChanged={changed} />))
  await act(async () => button('Edit').click())
  await act(async () => button('Test').click())
  expect(document.body.textContent).toContain('HTTP 404')
  await act(async () => button('Save').click())
  expect(calls.save).toHaveBeenCalledWith(config)
  expect(changed).toHaveBeenCalled()
})
