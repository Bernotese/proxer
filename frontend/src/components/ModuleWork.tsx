import { useId, type ReactNode } from 'react'
import type { Effect, Module, ModuleInput, Port, StepInfo } from '../types'
import { CodeBlock } from './ui'
import { Icon, stepLook } from './icons'

/**
 * What a module does, as the backend read it from its steps (engine/explain.py). The texts name files, packages and
 * inputs of a module somebody else may have written: they are only ever put on the page as text.
 */

/** A text with ‹what is set per machine› and `code` marked. */
export function Words({ children }: { children: string }) {
  return <>{children.split(/(‹[^‹›]*›|`[^`]*`)/).map((part, i) => i % 2 === 0 ? part
    : part[0] === '‹' ? <span key={i} className="filled-in" title="Set per machine">{part.slice(1, -1)}</span>
      : <code key={i}>{part.slice(1, -1)}</code>)}</>
}

// kind of an effect: its heading, the icon of the step that does it, the word that goes without saying there
const GROUPS: [Effect['kind'], string, string, string][] = [
  ['package', 'Packages', 'package', 'installed'],
  ['container', 'Containers', 'container', ''],
  ['service', 'Services', 'service', ''],
  ['user', 'Users', 'user', 'created'],
  ['file', 'Files', 'file', 'written'],
  ['folder', 'Folders', 'directory', 'created'],
  ['repository', 'Package sources', 'apt_repo', 'added'],
  ['command', 'Commands', 'command', 'runs when needed'],
  ['requirement', 'Conditions, or the module stops', 'requirement', 'or the module stops'],
]
const look = (kind: string): [string, string] => (kind === 'container' ? ['box', 'teal'] : kind === 'requirement' ? ['alert', 'amber'] : stepLook(kind))
const NAMES_OF_SOFTWARE = new Set<Effect['kind']>(['command', 'requirement'])  // these are labels, no paths or names

/** Everything the module changes on a machine, by kind, with names and conditions. */
export function EffectList({ effects, ports = [], onStep }: { effects: Effect[]; ports?: Port[]; onStep?: (n: number) => void }) {
  if (!effects.length && !ports.length) return <p className="muted small">It has no steps yet, so it changes nothing.</p>
  const name = (e: Effect) => NAMES_OF_SOFTWARE.has(e.kind) ? <Words>{e.name}</Words> : <span className="mono"><Words>{e.name}</Words></span>
  return (
    <dl className="effects">
      {GROUPS.map(([kind, title, icon, plain]) => {
        const all = effects.filter((e) => e.kind === kind)
        if (!all.length) return null
        // names without a word or a condition of their own share a line
        const short = kind === 'package' ? all.filter((e) => !e.when && e.does === plain) : []
        const rest = all.filter((e) => !short.includes(e))
        const [i, hue] = look(icon)
        return (
          <div key={kind} className="effect-group">
            <dt><span className={`tl-icon c-${hue}`}><Icon name={i} size={14} /></span>{title}</dt>
            {short.length > 0 && <dd className="effect-names">{short.map((e) => <span key={e.name} className="mono"><Words>{e.name}</Words></span>)}</dd>}
            {rest.map((e, n) => (
              <dd key={n}>
                {name(e)}{e.does !== plain && <span className="muted"> {e.does}</span>}
                {onStep && e.steps.length > 0 && kind === 'command' && <> <StepLink n={e.steps[0]} onStep={onStep} /></>}
                {e.when && <div className="muted small">{kind === 'requirement' ? 'checked only if' : 'only if'} <Words>{e.when}</Words>{e.otherwise ? `, otherwise ${e.otherwise}` : ''}</div>}
              </dd>
            ))}
          </div>
        )
      })}
      {ports.length > 0 && (
        <div className="effect-group">
          <dt><span className="tl-icon c-purple"><Icon name="plug" size={14} /></span>Ports</dt>
          {ports.map((p) => <dd key={`${p.port}${p.proto}`}><span className="mono">{p.port}/{p.proto ?? 'tcp'}</span>{p.label && <span className="muted"> {p.label}</span>}</dd>)}
        </div>
      )}
    </dl>
  )
}

const some = (names: string[], most = 2) => names.slice(0, most).join(', ') + (names.length > most ? ` and ${names.length - most} more` : '')
const bare = (s: string) => s.replace(/[‹›`]/g, '')

// what is only there to fetch the software says nothing about a module
const HELPERS = new Set(['ca-certificates', 'curl', 'apt-transport-https', 'gnupg'])

// a condition that names an input, or one that nobody can say more about than that it depends
const BY_VALUES = /[“`‹]|the values ask for it/

/** One line for a card: what the module sets up, by name. What depends on its values comes in only when nothing else is there. */
export function setsUp(m: Pick<Module, 'effects'>): string {
  const all = m.effects ?? []
  const line = (list: Effect[]) => {
    const of = (kind: Effect['kind'], does = '') => [...new Set(list.filter((e) => e.kind === kind && e.does.startsWith(does)).map((e) => bare(e.name)))]
    const packages = of('package', 'installed').filter((p) => !HELPERS.has(p))
    const users = list.filter((e) => e.kind === 'user')
    const parts: string[] = []
    if (packages.length) parts.push(`installs ${some(packages)}`)
    if (of('container').length) parts.push(`starts ${some(of('container'))}`)
    if (of('service', 'runs').length) parts.push(`runs ${some(of('service', 'runs'))}`)
    if (users.length) parts.push(users.some((e) => e.name.includes('‹')) ? 'sets up users' : `sets up ${some(of('user'))}`)
    const files = of('file').length
    if (files && parts.length < 3) parts.push(`${files} ${files === 1 ? 'file' : 'files'}`)
    if (!parts.length && of('command').length) parts.push(`runs commands: ${some(of('command'))}`)
    return parts.join(' · ')
  }
  // a condition without a value of the machine is about its kind; one of two packages is there in any case
  const always = line(all.filter((e) => e.either || !BY_VALUES.test(e.when)))
  const text = always || line(all)
  return !text ? '' : always ? text[0].toUpperCase() + text.slice(1) : `Depending on its values: ${text}`
}

/** What a module does, closed until asked for: for the places where one picks a module. */
export function WhatItDoes({ m }: { m: Module }) {
  if (!m.effects || !(m.effects.length + m.ports.length)) return null
  return (
    <details className="what-it-does">
      <summary>What it does on the machine</summary>
      <EffectList effects={m.effects} ports={m.ports} />
    </details>
  )
}

export function StepLink({ n, onStep }: { n: number; onStep: (n: number) => void }) {
  return <button type="button" className="link small" onClick={() => onStep(n)}>step {n}</button>
}

const CODE = new Set(['cmd', 'content', 'unless', 'onlyif', 'env'])
const CODE_TITLE: Record<string, string> = { cmd: 'The command, run as root', content: 'What is written', unless: 'The check', onlyif: 'The check', env: 'Environment' }

function StepDetails({ s, inputs, handler }: { s: StepInfo; inputs: Record<string, ModuleInput>; handler?: boolean }) {
  const params = s.params ?? []
  // the check stands before what it guards
  const code = ['unless', 'onlyif', 'cmd', 'content', 'env'].flatMap((k) => params.filter((p) => p.key === k && p.value))
  return (
    <div className="step-details">
      {s.check && <p className="small"><strong>{handler ? 'When:' : 'Checked first:'}</strong> <Words>{s.check}</Words></p>}
      {code.map((p) => <figure key={p.key}><figcaption className="muted small">{CODE_TITLE[p.key]}</figcaption><CodeBlock code={p.value} /></figure>)}
      {s.source != null && <figure><figcaption className="muted small">The {s.kind === 'template' ? 'template' : 'file'}, as it is in the module</figcaption><CodeBlock code={s.source} /></figure>}
      {s.sensitive && <p className="muted small"><Icon name="lock" size={12} /> The file is private: its content is never shown in a run or a drift report.</p>}
      <dl className="step-params small">
        <dt>type</dt><dd><code>{s.kind || '?'}</code></dd>
        {params.filter((p) => !CODE.has(p.key)).map((p) => <Param key={p.key} name={p.key}><code>{p.value}</code>{p.default && <span className="muted"> default</span>}</Param>)}
        {s.when && <Param name="when"><code>{s.when}</code></Param>}
        {!!s.inputs?.length && <Param name="inputs used">{s.inputs.map((k) => <span key={k} className="chip" title={k}>{inputs[k]?.label || k}</span>)}</Param>}
        {s.notify.length > 0 && <Param name="then">{s.notify.map((n) => <span key={n} className="chip"><Icon name="bell" size={11} /> {n}</span>)} <span className="muted">at the end, if this step changed something</span></Param>}
      </dl>
    </div>
  )
}

const Param = ({ name, children }: { name: string; children: ReactNode }) => <><dt>{name}</dt><dd>{children}</dd></>

/** A command of one line says more than any sentence about it. */
const oneLine = (s: StepInfo) => s.kind === 'command' && !(s.params?.find((p) => p.key === 'cmd')?.value.trim() ?? '\n').includes('\n')

/** The steps in their order: each as a sentence with its condition, and opened with its check, parameters and code. */
export function StepTimeline({ steps, handler, inputs = {}, anchor }: { steps: StepInfo[]; handler?: boolean; inputs?: Record<string, ModuleInput>; anchor?: string }) {
  const id = useId()
  return (
    <ol className={handler ? 'timeline handlers' : 'timeline'}>
      {steps.map((s, i) => {
        const requirement = s.effects?.[0]?.kind === 'requirement'
        const [icon, color] = requirement ? look('requirement') : stepLook(s.kind)
        const head = (
          <>
            <div className="row gap center wrap">
              <strong>{!handler && <span className="muted">{i + 1}. </span>}{s.label}</strong>
              {!handler && s.notify.map((n) => <span key={n} className="flag" title={`If this step changed something, ${n} runs at the end`}><Icon name="bell" size={11} /> {n}</span>)}
              {!handler && !s.guarded && <span className="flag warn-flag" title="A command without creates/unless/onlyif runs every time and is not checked for drift"><Icon name="alert" size={11} /> runs every time</span>}
            </div>
            {s.text ? <div>{s.each && <>For <Words>{s.each}</Words>: </>}<Words>{s.each ? s.text[0].toLowerCase() + s.text.slice(1) : s.text}</Words></div>
              : null}
            {s.main && s.main !== s.label && (!s.text || oneLine(s)) && <code className="tl-main">{s.main}</code>}
            {(s.when_text || s.when) && <div className="muted">Only if <Words>{s.when_text || `\`${s.when}\``}</Words>.</div>}
          </>
        )
        return (
          <li key={i}>
            <span className={`tl-icon c-${color}`}><Icon name={icon} size={14} /></span>
            {s.params
              ? <details className="tl-body" id={anchor && !handler ? `${anchor}-${i + 1}` : `${id}-${i}`}><summary><span className="tl-head">{head}</span><Icon name="right" size={14} className="tl-open" /></summary><StepDetails s={s} inputs={inputs} handler={handler} /></details>
              : <div className="tl-body">{head}</div>}
          </li>
        )
      })}
    </ol>
  )
}
