import type { ReactNode } from 'react'
import { Icon } from './icons'

/**
 * Shows the Markdown Proxer writes for Obsidian (backend/proxer/markdown.py), and only that: headings, tables, lists,
 * callouts, code, links and wikilinks. Everything becomes a React element with text in it; HTML in a page stays text.
 * `href`: the address of the page a wikilink leads to, null for one that is not in the set.
 */
export function Markdown({ text, href }: { text: string; href: (target: string) => string | null }) {
  return <div className="md">{blocks(text.split('\n'), href)}</div>
}

type Href = (target: string) => string | null

const ENTITY: Record<string, string> = { '&lt;': '<', '&gt;': '>', '&amp;': '&' }
const plain = (s: string) => s.replace(/\\([!-/:-@[-`{-~])|&(?:lt|gt|amp);/g, (m, c: string | undefined) => c ?? ENTITY[m])

// an escaped sign, code, a wikilink, a link to the web
const INLINE = /\\[!-/:-@[-`{-~]|`([^`]*)`|\[\[([^\]|\\]+)\\?\|([^\]]*)\]\]|\[((?:\\.|[^\]\\])*)\]\(<(https?:\/\/[^>\s]*)>\)/g

function inline(s: string, href: Href): ReactNode[] {
  const out: ReactNode[] = []
  let at = 0, words = ''
  const flush = () => { if (words) out.push(plain(words)); words = '' }
  for (const m of s.matchAll(INLINE)) {
    words += s.slice(at, m.index)
    at = m.index + m[0].length
    if (m[0][0] === '\\') { words += m[0]; continue }
    flush()
    const key = m.index
    if (m[1] !== undefined) out.push(<code key={key}>{m[1].replace(/\\\|/g, '|')}</code>)
    else if (m[2] !== undefined) {
      const to = href(m[2])
      out.push(to ? <a key={key} href={to}>{m[3]}</a> : <span key={key} className="md-own" title={`${m[2]}: a note of your own in the vault. Proxer does not create it.`}>{m[3]}</span>)
    } else out.push(<a key={key} href={m[5]} target="_blank" rel="noreferrer">{plain(m[4])}</a>)
  }
  words += s.slice(at)
  flush()
  return out
}

const cells = (line: string) => line.replace(/^\|\s?|\s?\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim())

function blocks(lines: string[], href: Href): ReactNode[] {
  const out: ReactNode[] = []
  let i = 0
  const take = (is: (l: string) => boolean) => { const from = i; while (i < lines.length && is(lines[i])) i++; return lines.slice(from, i) }
  if (lines[0] === '---') {
    i = 1
    const properties = take((l) => l !== '---')
    i++
    out.push(<details key="properties" className="md-properties"><summary>Properties</summary><pre className="code">{properties.join('\n')}</pre></details>)
  }
  while (i < lines.length) {
    const key = i, line = lines[i]
    const head = /^(#{1,6}) (.*)$/.exec(line)
    if (!line.trim()) i++
    else if (head) {
      i++
      // the page around it has the h1
      const Tag = head[1].length === 1 ? 'h2' : 'h3'
      out.push(<Tag key={key}>{inline(head[2], href)}</Tag>)
    } else if (line.startsWith('```')) {
      const what = line.slice(3).trim()
      i++
      const code = take((l) => !l.startsWith('```')).join('\n')
      i++
      out.push(<figure key={key} className="md-code">{what === 'mermaid' && <figcaption className="muted small">A diagram. Obsidian draws it.</figcaption>}<pre className="code" tabIndex={0}>{code}</pre></figure>)
    } else if (line.startsWith('|')) {
      const [top, , ...rows] = take((l) => l.startsWith('|')).map(cells)
      out.push(
        <div key={key} className="table-wrap" tabIndex={0} role="group" aria-label="Table"><table className="table"><thead><tr>{top.map((c, n) => <th key={n} scope="col">{inline(c, href)}</th>)}</tr></thead>
          <tbody>{rows.map((r, n) => <tr key={n}>{r.map((c, k) => <td key={k}>{inline(c, href)}</td>)}</tr>)}</tbody></table></div>)
    } else if (line.startsWith('>')) {
      const [first, ...rest] = take((l) => l.startsWith('>')).map((l) => l.replace(/^> ?/, ''))
      const kind = /^\[!(\w+)\] (.*)$/.exec(first)
      out.push(
        <div key={key} className={kind?.[1] === 'warning' ? 'md-callout warn' : 'md-callout'} role="note">
          {kind && <strong><Icon name={kind[1] === 'warning' ? 'alert' : 'file'} size={14} />{inline(kind[2], href)}</strong>}
          <p>{inline((kind ? rest : [first, ...rest]).join(' '), href)}</p>
        </div>)
    } else if (line.startsWith('- ')) {
      out.push(<ul key={key}>{take((l) => l.startsWith('- ')).map((l, n) => <li key={n}>{inline(l.slice(2), href)}</li>)}</ul>)
    } else {
      i++  // always goes on, whatever the line is
      out.push(<p key={key}>{inline([line, ...take((l) => !!l.trim() && !/^([|>#]|- |```)/.test(l))].join(' '), href)}</p>)
    }
  }
  return out
}
