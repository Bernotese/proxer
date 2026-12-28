import map from './docTargets.json'

/**
 * Where the UI links to in the documentation. `docTargets.json` is the one place that names the address of the
 * docs and their pages: name -> [page with anchor, what the page is about]. scripts/check-docs-links.mjs says
 * whether every page and anchor exists.
 */
export type DocsPage = keyof typeof map.targets

export const DOCS_BASE = map.base
export const docsUrl = (page: DocsPage) => DOCS_BASE + map.targets[page][0]
/** What the page is about, for the name of the link: "Docs: <about>". */
export const docsAbout = (page: DocsPage) => map.targets[page][1]
