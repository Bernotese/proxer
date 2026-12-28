#!/usr/bin/env node
// Does every page and heading the UI links to exist in the documentation?
//   npm run docs:check                    asks the published site
//   npm run docs:check -- ../../proxer-docs/dist   reads a local build of proxer-docs instead
// Not part of CI: the documentation is a repository of its own, and a change there must not turn this one red.
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../../', import.meta.url))
const read = (file) => readFileSync(join(root, file), 'utf8')
const { base, targets } = JSON.parse(read('frontend/src/docTargets.json'))
const dist = process.argv[2] && resolve(process.argv[2])

const links = Object.entries(targets).map(([name, [page]]) => [`docTargets.json: ${name}`, page])
// The backend's own links: the last value of every Feature in needs.py, and what updatecheck.py adds to DOCS_SITE.
const needs = read('backend/proxer/needs.py')
const features = [...needs.matchAll(/^    "(\w+)": Feature\(([\s\S]*?),?\n\s+"([a-z0-9#/-]+)"\),$/gm)]
for (const [, name, , page] of features) links.push([`needs.py: ${name}`, page])
if (!features.length || features.length !== [...needs.matchAll(/": Feature\($/gm)].length) {
  throw new Error('the features of needs.py could not be read')
}
for (const [, page] of read('backend/proxer/updatecheck.py').matchAll(/DOCS_SITE \+ "([^"]+)"/g)) {
  links.push(['updatecheck.py', page])
}

const pages = new Map()
async function load(path) {
  if (dist) {
    try {
      return readFileSync(join(dist, path, 'index.html'), 'utf8')
    } catch {
      return null
    }
  }
  const answer = await fetch(base + path)
  if (answer.status === 404) return null
  if (!answer.ok) throw new Error(`${base + path}: HTTP ${answer.status}`)
  return answer.text()
}

const wrong = []
for (const [where, link] of links) {
  const [path, anchor] = link.split('#')
  if (!pages.has(path)) pages.set(path, await load(path))
  const html = pages.get(path)
  if (html === null) wrong.push(`${where}: no page ${path}`)
  else if (anchor && !html.includes(` id="${anchor}"`)) wrong.push(`${where}: no heading #${anchor} on ${path}`)
}
for (const line of wrong) console.error(line)
console.log(`${links.length} links to ${pages.size} pages of ${dist ?? base}: ${wrong.length} wrong`)
process.exitCode = wrong.length ? 1 : 0
