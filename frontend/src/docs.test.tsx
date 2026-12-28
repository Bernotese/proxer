import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import DocsLink from './components/DocsLink'
import map from './docTargets.json'
import { docsUrl } from './docs'

// Whether the pages exist is what `npm run docs:check` looks up; it needs the documentation, so it is not a test.
const sources = Object.entries(import.meta.glob<string>('./**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }))
  .filter(([file]) => !file.includes('.test.')).map(([, text]) => text).join('\n')

describe('the links to the documentation', () => {
  it('name a page and say what it is about', () => {
    expect(map.base).toMatch(/^https:\/\/.+\/$/)
    for (const [name, target] of Object.entries(map.targets)) {
      expect(target, name).toHaveLength(2)
      expect(target[0], name).toMatch(/^([a-z0-9-]+\/)+(#[a-z0-9-]+)?$/)
      expect(target[1].trim(), name).not.toBe('')
    }
  })

  it('are all in use', () => {
    const unused = Object.keys(map.targets).filter((name) => !sources.includes(`'${name}'`) && !sources.includes(`"${name}"`))
    expect(unused).toEqual([])
  })

  it('have their address in one place', () => {
    expect(sources).not.toContain(map.base)
  })

  it('open in a new tab and say so', () => {
    const box = document.createElement('div')
    box.innerHTML = renderToStaticMarkup(<DocsLink to="replace" />)
    const link = box.querySelector('a')!
    expect(link.getAttribute('aria-label')).toMatch(/^Docs: .+ \(new tab\)$/)
    expect(link.href).toBe(docsUrl('replace'))
    expect(link.target).toBe('_blank')
    expect(link.textContent).toBe('Docs')
  })
})
