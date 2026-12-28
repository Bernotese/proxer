import { useState } from 'react'

/** SSH keys contain spaces and may contain commas in the comment: one per line, kept as typed while editing. */
export default function SshKeysInput({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [text, setText] = useState(() => value.join('\n'))
  const [focused, setFocused] = useState(false)
  const parse = (t: string) => t.split('\n').map((x) => x.trim()).filter(Boolean)
  const same = (a: string[], b: string[]) => a.length === b.length && a.every((x, i) => x === b[i])
  const shown = focused || same(parse(text), value) ? text : value.join('\n')
  return <textarea rows={4} className="mono" value={shown} onFocus={() => { setText(shown); setFocused(true) }} onBlur={() => setFocused(false)}
    onChange={(e) => { setText(e.target.value); onChange(parse(e.target.value)) }} />
}
