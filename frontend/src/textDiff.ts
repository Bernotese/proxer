/** A unified diff as rows, with the parts of a line that changed. Without its looks: components/DiffView.tsx. */

/** A stretch of a line; `hit`: this is what changed in it. */
export type Piece = { text: string; hit: boolean }
export type LineRow = { kind: 'add' | 'del' | 'same'; n: number | null; pieces: Piece[] }
export type DiffRow =
  | LineRow
  | { kind: 'gap'; text: string; raw: string }  // what is between two parts of the file
  | { kind: 'file'; text: string }
  | { kind: 'note'; text: string }

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/

/** The text before the diff of a file ("content differs"), and the diff itself ('' without one). */
export function splitDiff(text = ''): [string, string] {
  const at = text.search(/^--- .*\n\+\+\+ /m)
  return at < 0 ? [text, ''] : [text.slice(0, at).trim(), text.slice(at)]
}

/** The rows of a unified diff. Inside a hunk only its first sign counts: a removed line "-- x" is not the name of a file. */
export function diffRows(diff: string): DiffRow[] {
  const rows: DiffRow[] = []
  const files = (diff.match(/^--- .*\n\+\+\+ .*\n@@ /gm) ?? []).length
  let old = 0, now = 0, oldLeft = 0, nowLeft = 0, known = false, last = 1
  const line = (kind: 'add' | 'del' | 'same', text: string, n: number | null) => rows.push({ kind, n, pieces: [{ text, hit: false }] })
  for (const l of diff.replace(/\n$/, '').split('\n')) {
    const h = HUNK.exec(l)
    if (h) {  // never content: that starts with a space, + or −
      old = Number(h[1]); now = Number(h[3]); oldLeft = Number(h[2] ?? 1); nowLeft = Number(h[4] ?? 1); known = true
      // the start of a file needs no word about where it is
      if (now > last || 'pieces' in (rows[rows.length - 1] ?? {})) rows.push({ kind: 'gap', text: `Line ${now || old}${h[5] ? `, after “${h[5].trim()}”` : ''}`, raw: l })
      last = now + nowLeft
      continue
    }
    const inside = oldLeft > 0 || nowLeft > 0
    if (!inside && (/^(---|\+\+\+) /.test(l) || (!known && /^(diff |index )/.test(l)))) {
      // the name of the only file is written above the diff already
      if (files > 1 && l.startsWith('+++ ')) { rows.push({ kind: 'file', text: l.slice(4).replace(/^b\//, '') }); last = 1 }
      continue
    }
    if (l.startsWith('\\')) { rows.push({ kind: 'note', text: l.slice(1).trim() }); continue }
    if (!known && !/^[+\- ]/.test(l)) { if (l) rows.push({ kind: 'note', text: l }); continue }
    if (l.startsWith('+')) { line('add', l.slice(1), known ? now++ : null); nowLeft-- }
    else if (l.startsWith('-')) { line('del', l.slice(1), known ? old++ : null); oldLeft-- }
    else { line('same', l.slice(1), known ? now++ : null); old++; oldLeft--; nowLeft-- }
  }
  return marked(rows)
}

/** The rows of two texts compared as a whole: what is the same at the start and the end stays, the rest is out and in. */
export function textRows(from: string, to: string): DiffRow[] {
  const a = from.split('\n'), b = to.split('\n')
  let start = 0, end = 0
  while (start < Math.min(a.length, b.length) && a[start] === b[start]) start++
  while (end < Math.min(a.length, b.length) - start && a[a.length - 1 - end] === b[b.length - 1 - end]) end++
  const row = (kind: 'add' | 'del' | 'same') => (text: string): DiffRow => ({ kind, n: null, pieces: [{ text, hit: false }] })
  return marked([...a.slice(0, start).map(row('same')), ...a.slice(start, a.length - end).map(row('del')), ...b.slice(start, b.length - end).map(row('add')), ...a.slice(a.length - end).map(row('same'))])
}

const words = (s: string) => s.match(/[\p{L}\p{N}_]+|\s+|./gu) ?? []
const MAX_WORDS = 300  // a longer line is shown without marks: comparing it takes too long
const NEAR = 4         // how many of the new lines are looked at for the one that replaces an old line
const ALIKE = .5       // less in common than this: another line, not the old one changed

/** What two lines have in common, as flags per word, and how much of them that is (0..1). */
function compare(a: string[], b: string[]): { a: boolean[]; b: boolean[]; alike: number } | null {
  if (a.length > MAX_WORDS || b.length > MAX_WORDS) return null
  const w = b.length + 1, t = new Uint32Array((a.length + 1) * w)
  const size = (s: string) => s.trim().length
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--)
    t[i * w + j] = a[i] === b[j] ? t[(i + 1) * w + j + 1] + size(a[i]) * 4 + 1 : Math.max(t[(i + 1) * w + j], t[i * w + j + 1])
  const x = a.map(() => false), y = b.map(() => false)
  let common = 0
  for (let i = 0, j = 0; i < a.length && j < b.length;) {
    if (a[i] === b[j]) { x[i++] = y[j++] = true; common += size(b[j - 1]) }
    else if (t[(i + 1) * w + j] >= t[i * w + j + 1]) i++; else j++
  }
  const all = [...a, ...b].reduce((n, s) => n + size(s), 0)
  return { a: x, b: y, alike: all ? (2 * common) / all : 0 }
}

const pieces = (list: string[], kept: boolean[]): Piece[] => {
  const out: Piece[] = []
  list.forEach((text, i) => {
    // a space between two changed words belongs to them
    const hit = !kept[i] || (!text.trim() && i > 0 && i < list.length - 1 && !kept[i - 1] && !kept[i + 1])
    const last = out[out.length - 1]
    if (last && last.hit === hit) last.text += text; else out.push({ text, hit })
  })
  return out
}

/** Marks in the lines that were changed what exactly did. A line that is new or gone as a whole gets no marks. */
function marked(rows: DiffRow[]): DiffRow[] {
  const text = (r: DiffRow) => ('pieces' in r ? r.pieces[0].text : '')
  for (let i = 0; i < rows.length;) {
    if (rows[i].kind !== 'del') { i++; continue }
    let mid = i
    while (rows[mid]?.kind === 'del') mid++
    let end = mid
    while (rows[end]?.kind === 'add') end++
    for (let d = i, next = mid; d < mid && next < end; d++) {
      const old = words(text(rows[d]))
      let best: { at: number; to: string[]; c: NonNullable<ReturnType<typeof compare>> } | null = null
      for (let at = next; at < Math.min(end, next + NEAR); at++) {
        const to = words(text(rows[at])), c = compare(old, to)
        if (c && c.alike >= ALIKE && c.alike > (best?.c.alike ?? 0)) best = { at, to, c }
      }
      if (!best) continue
      const a = rows[d], b = rows[best.at]
      if ('pieces' in a && 'pieces' in b) { a.pieces = pieces(old, best.c.a); b.pieces = pieces(best.to, best.c.b) }
      next = best.at + 1
    }
    i = Math.max(end, i + 1)
  }
  return rows
}

const AROUND = 3
/** The same rows with long unchanged stretches as a list of their own, to be folded: AROUND lines stay in sight next to a change. */
export function folded(rows: DiffRow[]): (DiffRow | DiffRow[])[] {
  const out: (DiffRow | DiffRow[])[] = []
  for (let i = 0; i < rows.length;) {
    if (rows[i].kind !== 'same') { out.push(rows[i++]); continue }
    let end = i
    while (rows[end]?.kind === 'same') end++
    const a = i === 0 ? i : i + AROUND, b = end === rows.length ? end : end - AROUND
    if (b - a < 4) out.push(...rows.slice(i, end))  // folding fewer lines saves nothing
    else out.push(...rows.slice(i, a), rows.slice(a, b), ...rows.slice(b, end))
    i = end
  }
  return out
}
