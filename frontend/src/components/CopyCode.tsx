import { useState } from 'react'
import { copyText } from '../copy'
import { Icon } from './icons'

/** A command or reference that a click copies. */
export function CopyCode({ text }: { text: string }) {
  const [ok, setOk] = useState(false)
  return (
    <button type="button" className="copy-code" title="Copy" onClick={() => { copyText(text).then(() => { setOk(true); window.setTimeout(() => setOk(false), 1500) }).catch(() => {}) }}>
      <code>{text}</code><Icon name={ok ? 'check' : 'copy'} size={13} />
    </button>
  )
}
