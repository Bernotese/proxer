/**
 * Proxer's line icons: 24x24 grid, 1.75 stroke, round caps, stroke = currentColor. No icon package.
 * MODULE_PATHS are the icons a module can pick (see ICON_NAMES); UI_PATHS are used by the app chrome.
 */
const MODULE_PATHS: Record<string, string[]> = {
  photo: ['M4 5h16v14H4z', 'M8.5 8.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3z', 'm4 17 5-4 3 2.5 4-4.5 4 4'],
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
  router: ['M3 14h18v6H3z', 'M7 17h.01', 'M11 17h.01', 'M8 10a6 6 0 0 1 8 0', 'M5.5 7.5a9.5 9.5 0 0 1 13 0'],
  network: ['M9 3h6v5H9z', 'M3 16h6v5H3z', 'M15 16h6v5h-6z', 'M12 8v4', 'M6 16v-4h12v4'],
  key: ['M14.5 9.5a4.5 4.5 0 1 0-4 4.47', 'M10.5 14 20 4.5', 'm16 8.5 2.5 2.5', 'm18.5 6 2 2'],
  lock: ['M5 11h14v10H5z', 'M8 11V7a4 4 0 0 1 8 0v4', 'M12 15v2'],
  chat: ['M4 4.5h16v11.5h-9l-4.5 4v-4H4z', 'M8 9h8M8 12h5'],
  mail: ['M3 5h18v14H3z', 'm3 6 9 7 9-7'],
  cloud: ['M7 18a4 4 0 0 1-.6-7.95A6 6 0 0 1 18 9a4.5 4.5 0 0 1-.5 9z'],
  disc: ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4z'],
}

const UI_PATHS: Record<string, string[]> = {
  users: ['M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z', 'M3 21v-1a6 6 0 0 1 12 0v1', 'M16 3.1a4 4 0 0 1 0 7.8', 'M21 21v-1a6 6 0 0 0-4-5.7'],
  plus: ['M12 5v14', 'M5 12h14'],
  edit: ['M4 20h4L19 9l-4-4L4 16z', 'm13.5 6.5 4 4'],
  copy: ['M8 8h12v12H8z', 'M4 16V4h12'],
  trash: ['M4 7h16', 'M10 11v6', 'M14 11v6', 'M6 7l1 13h10l1-13', 'M9 7V4h6v3'],
  up: ['m6 15 6-6 6 6'],
  down: ['m6 9 6 6 6-6'],
  right: ['m9 6 6 6-6 6'],
  arrow: ['M5 12h14', 'm13 6 6 6-6 6'],
  external: ['M8 16 17 7', 'M9 7h8v8'],
  check: ['m5 12 5 5 9-10'],
  x: ['M6 6l12 12', 'M18 6 6 18'],
  alert: ['M12 3 2 20h20z', 'M12 10v4', 'M12 17h.01'],
  bell: ['M6 16V11a6 6 0 1 1 12 0v5l2 2H4z', 'M10 21h4'],
  loop: ['M17 2l3 3-3 3', 'M4 11V9a4 4 0 0 1 4-4h12', 'M7 22l-3-3 3-3', 'M20 13v2a4 4 0 0 1-4 4H4'],
  filter: ['M4 5h16l-6 8v6l-4-2v-4z'],
  map: ['M9 4 3 6v14l6-2 6 2 6-2V4l-6 2z', 'M9 4v14', 'M15 6v14'],
  grid: ['M4 4h7v7H4z', 'M13 4h7v7h-7z', 'M4 13h7v7H4z', 'M13 13h7v7h-7z'],
  link: ['M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1', 'M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1'],
  plug: ['M9 2v6', 'M15 2v6', 'M6 8h12v3a6 6 0 0 1-12 0z', 'M12 17v5'],
  bolt: ['M13 3 5 14h6l-1 7 8-11h-6z'],
  code: ['m8 7-5 5 5 5', 'm16 7 5 5-5 5'],
  list: ['M9 6h11', 'M9 12h11', 'M9 18h11', 'M4.5 6h.01', 'M4.5 12h.01', 'M4.5 18h.01'],
  gauge: ['M4 18a9 9 0 1 1 16 0', 'm12 14 4-5', 'M12 14h.01'],
  // app chrome
  host: ['M6 6h12v12H6z', 'M10 10h4v4h-4z', 'M9 3v3', 'M15 3v3', 'M9 18v3', 'M15 18v3', 'M3 9h3', 'M3 15h3', 'M18 9h3', 'M18 15h3'],
  screen: ['M3 4h18v12H3z', 'M8 20h8', 'M12 16v4'],
  dashboard: ['M4 4h7v9H4z', 'M13 4h7v5h-7z', 'M13 11h7v9h-7z', 'M4 15h7v5H4z'],
  machines: ['M4 3h16v5H4z', 'M4 10h16v5H4z', 'M4 17h16v4H4z', 'M7 5.5h.01', 'M7 12.5h.01', 'M7 19h.01', 'M11 5.5h6', 'M11 12.5h6'],
  image: ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z', 'M12 3v4'],
  updates: ['M12 20V9', 'm7 13 5-5 5 5', 'M5 4h14'],
  modules: ['M4 4h7v7H4z', 'M13 13h7v7h-7z', 'M17.5 4v6', 'M14.5 7h6', 'M4 13h7v7H4z'],
  jobs: ['M5 4l14 8-14 8z'],
  clock: ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 7v5l3 2'],
  log: ['M5 3h14v18H5z', 'M8.5 8h7', 'M8.5 12h7', 'M8.5 16h4'],
  history: ['M3.5 12a8.5 8.5 0 1 0 2.5-6', 'M3.5 4v4h4', 'M12 8v4l3 2'],
  settings: ['M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z', 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z'],
  more: ['M5 12a1 1 0 1 0 2 0 1 1 0 0 0-2 0z', 'M11 12a1 1 0 1 0 2 0 1 1 0 0 0-2 0z', 'M17 12a1 1 0 1 0 2 0 1 1 0 0 0-2 0z'],
  variables: ['M8 4c-2 0-3 1-3 3v2c0 1.5-1 3-2 3 1 0 2 1.5 2 3v2c0 2 1 3 3 3', 'M16 4c2 0 3 1 3 3v2c0 1.5 1 3 2 3-1 0-2 1.5-2 3v2c0 2-1 3-3 3', 'M10 12h4'],
  search: ['M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z', 'm20 20-4-4'],
  menu: ['M4 7h16', 'M4 12h16', 'M4 17h16'],
  sun: ['M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z', 'M12 2v2', 'M12 20v2', 'M4.9 4.9l1.4 1.4', 'M17.7 17.7l1.4 1.4', 'M2 12h2', 'M20 12h2', 'M4.9 19.1l1.4-1.4', 'M17.7 6.3l1.4-1.4'],
  moon: ['M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z'],
  auto: ['M12 3a9 9 0 1 0 0 18z', 'M12 3a9 9 0 0 1 0 18'],
  logout: ['M15 4h4v16h-4', 'M10 8l-4 4 4 4', 'M6 12h10'],
  power: ['M12 3v8', 'M6.3 6.3a8 8 0 1 0 11.4 0'],
  reboot: ['M20 12a8 8 0 1 1-2.3-5.7', 'M20 4v4h-4'],
  play: ['M7 4l12 8-12 8z'],
  wrench: ['M14.5 6.5a4 4 0 0 0 5 5L11 20a2.1 2.1 0 0 1-3-3l8.5-8.5a4 4 0 0 1-2-2z'],
  eye: ['M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z', 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z'],
  commit: ['M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z', 'M3 12h5', 'M16 12h5'],
}

/** Icons a module may choose in the module editor. */
export const ICON_NAMES = Object.keys(MODULE_PATHS)

export function Icon({ name, size = 16, className }: { name: string; size?: number; className?: string }) {
  const paths = MODULE_PATHS[name] ?? UI_PATHS[name] ?? MODULE_PATHS.puzzle
  return (
    <svg className={className ? `icon ${className}` : 'icon'} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {paths.map((d) => <path key={d} d={d} />)}
    </svg>
  )
}

/** Colour and icon per category and per step type, used across the module pages. */
const CATEGORY: Record<string, [string, string]> = {
  system: ['server', 'blue'], containers: ['box', 'teal'], web: ['globe', 'amber'], databases: ['database', 'purple'],
  monitoring: ['activity', 'green'], security: ['shield', 'red'], network: ['network', 'teal'],
  backup: ['disc', 'green'], documents: ['file', 'blue'], media: ['photo', 'purple'], ai: ['terminal', 'purple'],
  development: ['code', 'amber'],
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
