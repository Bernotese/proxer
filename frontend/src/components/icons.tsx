/** A small set of line icons (24x24, stroke = currentColor), so the UI needs no icon package. */
const PATHS: Record<string, string[]> = {
  server: ['M4 4h16v6H4z', 'M4 14h16v6H4z', 'M8 7h.01', 'M8 17h.01'],
  box: ['M12 3 3 7.5v9L12 21l9-4.5v-9z', 'M3 7.5 12 12l9-4.5', 'M12 12v9'],
  layers: ['m12 3 9 5-9 5-9-5z', 'm3 13 9 5 9-5', 'm3 17.5 9 5 9-5'],
  globe: ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M3 12h18', 'M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z'],
  database: ['M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z', 'M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6', 'M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3'],
  activity: ['M3 12h4l3-8 4 16 3-8h4'],
  shield: ['M12 3 4 6v6c0 4.5 3.4 8.3 8 9 4.6-.7 8-4.5 8-9V6z', 'm9 12 2 2 4-4'],
  terminal: ['m5 7 5 5-5 5', 'M12 18h7'],
  package: ['M12 3 3 7.5v9L12 21l9-4.5v-9z', 'm7.5 5.3 9 4.5', 'M3 7.5 12 12l9-4.5', 'M12 12v9'],
  repo: ['M6 3v12', 'M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6z', 'M6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6z', 'M18 9a9 9 0 0 1-9 9'],
  file: ['M14 3H6v18h12V7z', 'M14 3v4h4', 'M9 13h6', 'M9 17h6'],
  template: ['M14 3H6v18h12V7z', 'M14 3v4h4', 'm10 12-2 2 2 2', 'm14 12 2 2-2 2'],
  folder: ['M3 6h6l2 2h10v11H3z'],
  line: ['M4 6h16', 'M4 12h10', 'M4 18h16', 'M17 10l3 2-3 2'],
  download: ['M12 4v11', 'm7 10 5 5 5-5', 'M5 20h14'],
  service: ['M12 3v9', 'M7.5 6.5a7 7 0 1 0 9 0'],
  user: ['M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z', 'M4 21c1-4 4.5-6 8-6s7 2 8 6'],
  puzzle: ['M9 4h4v2a2 2 0 1 0 4 0V4h3v6h-2a2 2 0 1 0 0 4h2v6h-6v-2a2 2 0 1 0-4 0v2H4v-6h2a2 2 0 1 0 0-4H4V4z'],
  plus: ['M12 5v14', 'M5 12h14'],
  edit: ['M4 20h4L19 9l-4-4L4 16z', 'm13.5 6.5 4 4'],
  copy: ['M8 8h12v12H8z', 'M4 16V4h12'],
  trash: ['M4 7h16', 'M10 11v6', 'M14 11v6', 'M6 7l1 13h10l1-13', 'M9 7V4h6v3'],
  up: ['m6 15 6-6 6 6'],
  down: ['m6 9 6 6 6-6'],
  arrow: ['M5 12h14', 'm13 6 6 6-6 6'],
  check: ['m5 12 5 5 9-10'],
  alert: ['M12 3 2 20h20z', 'M12 10v4', 'M12 17h.01'],
  bell: ['M6 16V11a6 6 0 1 1 12 0v5l2 2H4z', 'M10 21h4'],
  loop: ['M17 2l3 3-3 3', 'M4 11V9a4 4 0 0 1 4-4h12', 'M7 22l-3-3 3-3', 'M20 13v2a4 4 0 0 1-4 4H4'],
  filter: ['M4 5h16l-6 8v6l-4-2v-4z'],
  map: ['M9 4 3 6v14l6-2 6 2 6-2V4l-6 2z', 'M9 4v14', 'M15 6v14'],
  grid: ['M4 4h7v7H4z', 'M13 4h7v7h-7z', 'M4 13h7v7H4z', 'M13 13h7v7h-7z'],
  link: ['M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1', 'M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1'],
  plug: ['M9 2v6', 'M15 2v6', 'M6 8h12v3a6 6 0 0 1-12 0z', 'M12 17v5'],
  code: ['m8 7-5 5 5 5', 'm16 7 5 5-5 5'],
  list: ['M9 6h11', 'M9 12h11', 'M9 18h11', 'M4.5 6h.01', 'M4.5 12h.01', 'M4.5 18h.01'],
}

export const ICON_NAMES = Object.keys(PATHS).filter((k) => !['plus', 'edit', 'copy', 'trash', 'up', 'down', 'arrow', 'check', 'alert', 'bell', 'loop', 'filter', 'map', 'grid', 'link', 'plug', 'code', 'list'].includes(k))

export function Icon({ name, size = 16, className }: { name: string; size?: number; className?: string }) {
  const paths = PATHS[name] ?? PATHS.puzzle
  return (
    <svg className={className ? `icon ${className}` : 'icon'} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {paths.map((d) => <path key={d} d={d} />)}
    </svg>
  )
}

/** Colour and icon per category and per step type, used across the module pages. */
const CATEGORY: Record<string, [string, string]> = {
  system: ['server', 'blue'], containers: ['box', 'teal'], web: ['globe', 'amber'], databases: ['database', 'purple'],
  monitoring: ['activity', 'green'], security: ['shield', 'red'],
}
export const categoryLook = (category: string, icon?: string): [string, string] => {
  const [i, c] = CATEGORY[category.toLowerCase()] ?? ['puzzle', 'gray']
  return [icon || i, c]
}

export const STEP_LOOK: Record<string, [string, string]> = {
  package: ['package', 'blue'], apt_repo: ['repo', 'purple'], file: ['file', 'teal'], template: ['template', 'teal'],
  directory: ['folder', 'gray'], line: ['line', 'teal'], download: ['download', 'amber'], service: ['service', 'green'],
  user: ['user', 'pink'], command: ['terminal', 'coral'],
}
export const stepLook = (kind: string): [string, string] => STEP_LOOK[kind] ?? ['puzzle', 'gray']
