import type { HostSupport } from '../types'

/** Distributions and architectures the bootstrap package and the modules are made for. */
export default function HostSupported({ support }: { support: HostSupport }) {
  return (
    <dl className="facts host-facts small">
      {support.os.map((o) => (
        <div key={o.id}><dt>{o.label}</dt><dd>{o.versions.join(', ')}{o.note && <div className="muted">{o.note}</div>}</dd></div>
      ))}
      <div><dt>Architectures</dt><dd>{support.arch.map((a) => `${a.label} (${a.id})`).join(', ')}</dd></div>
    </dl>
  )
}
