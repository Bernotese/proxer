import { docsAbout, docsUrl, type DocsPage } from '../docs'
import { Icon } from './icons'

type Props = { to: DocsPage } | { href: string; about: string }  // the second: an address the API names

/**
 * The link to the documentation, in a new tab. It stands where an explanation would: at most one in the head of a
 * page and one in a card, never in the hint of a field (that is inside its label). It reads "Docs" and says to a
 * screen reader and in its tooltip what it leads to.
 */
export default function DocsLink(props: Props) {
  const [href, about] = 'to' in props ? [docsUrl(props.to), docsAbout(props.to)] : [props.href, props.about]
  const name = `Docs: ${about} (new tab)`
  return <a className="docs-link" href={href} target="_blank" rel="noreferrer" aria-label={name} title={name}>Docs<Icon name="external" size={12} /></a>
}
