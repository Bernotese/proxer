/**
 * Colour and marks: which hue and icon stands for what, and the logos of other projects. A hue says what a thing is,
 * never how it is: states stay a lamp and a word. So it is only used on an icon, a tile and the parts of the memory bar.
 */
import debian from '../assets/logos/debian.svg'
import httpd from '../assets/logos/httpd.svg'
import prometheus from '../assets/logos/prometheus.svg'
import qemu from '../assets/logos/qemu.svg'
import restic from '../assets/logos/restic.png'
import zsh from '../assets/logos/zsh.svg'
import type { AuditArea } from '../types'
import { categoryLook, Icon } from './icons'

export type Look = [icon: string, hue: string]

/** The logos Proxer may show, with what their owners ask for in return: shown under Settings > Logos and in NOTICE. */
export const LOGOS = {
  debian: { src: debian, name: 'Debian', home: 'https://www.debian.org', credit: 'The Debian Open Use Logo, copyright 1999 Software in the Public Interest, Inc.', licence: 'CC BY-SA 3.0' },
  httpd: { src: httpd, name: 'Apache HTTP Server', home: 'https://httpd.apache.org', credit: 'Apache HTTP Server and its logo are trademarks of The Apache Software Foundation.', licence: 'Apache License 2.0' },
  prometheus: { src: prometheus, name: 'Prometheus', home: 'https://prometheus.io', credit: 'Prometheus and its logo are trademarks of The Linux Foundation.', licence: 'Trademark usage guidelines' },
  qemu: { src: qemu, name: 'QEMU', home: 'https://www.qemu.org', credit: 'The QEMU logo by Benoît Canet.', licence: 'CC BY 3.0' },
  restic: { src: restic, name: 'restic', home: 'https://restic.net', credit: 'The restic logo, copyright 2014 Alexander Neumann, scaled down.', licence: 'BSD 2-Clause' },
  zsh: { src: zsh, name: 'Zsh', home: 'https://www.zsh.org', credit: 'The Zsh logo by Justin Dorfman and contributors.', licence: 'CC BY-SA 4.0' },
}
type LogoId = keyof typeof LOGOS
const MODULE_LOGO: Record<string, LogoId> = {
  apache: 'httpd', 'mysql-exporter': 'prometheus', 'node-exporter': 'prometheus', prometheus: 'prometheus', 'qemu-guest-agent': 'qemu', 'restic-backup': 'restic', zsh: 'zsh',
}

/** A small mark has less air around it. */
const box = (size: number) => ({ width: size + (size < 15 ? 10 : 16), height: size + (size < 15 ? 10 : 16) })

/** An icon on a square in its hue. Decoration next to a name, so it is hidden from screen readers. */
export function IconTile({ look: [icon, hue], size = 16 }: { look: Look; size?: number }) {
  return <span className={`mod-icon c-${hue}`} style={box(size)} aria-hidden="true"><Icon name={icon} size={size} /></span>
}

/** The mark of a module: the logo of the software where there is one Proxer may show, else the icon of its category. */
export function ModIcon({ m, size = 20 }: { m: { id?: string; category: string; icon: string }; size?: number }) {
  const logo = m.id ? MODULE_LOGO[m.id] : undefined
  if (!logo) return <IconTile look={categoryLook(m.category, m.icon)} size={size} />
  return <span className="mod-icon logo" style={box(size)}><img src={LOGOS[logo].src} alt="" /></span>
}

/** The logo of the system an image or a template brings, in the size of the text beside it. */
export function OsLogo({ image }: { image: string }) {
  return /^debian/i.test(image) ? <img className="os-logo" src={debian} alt="" /> : null
}

/** What kind of machine it is. */
export const KIND_LOOK: Record<'vm' | 'container' | 'host', Look> = { vm: ['server', 'blue'], container: ['box', 'teal'], host: ['host', 'coral'] }

/** Area of the side bar -> hue. */
export const AREA_HUE: Record<string, string> = { overview: 'blue', dashboard: 'purple', apps: 'pink', machines: 'teal', network: 'purple', storage: 'coral', services: 'blue', activity: 'blue', blocks: 'blue', chat: 'teal', settings: 'gray' }

const RUN: Record<string, Look> = {
  check: ['eye', 'purple'], drift: ['eye', 'purple'], 'service-check': ['activity', 'purple'], 'space-check': ['disc', 'purple'], apply: ['server', 'blue'], deploy: ['play', 'blue'], configure: ['wrench', 'blue'],
  'vm-backup': ['disc', 'coral'], 'vm-restore': ['disc', 'coral'], 'restore-test': ['disc', 'coral'], power: ['power', 'gray'], destroy: ['trash', 'gray'], 'module-remove': ['modules', 'gray'], 'app-remove': ['grid', 'gray'],
  pipeline: ['jobs', 'pink'], 'image-build': ['image', 'teal'], updates: ['updates', 'teal'], upgrade: ['updates', 'teal'], 'app-install': ['grid', 'pink'], certificate: ['shield', 'purple'],
  'vm-rename': ['edit', 'gray'], command: ['terminal', 'blue'], http: ['link', 'coral'], wait: ['clock', 'gray'],
}
const TARGET: Record<string, Look> = { dns: ['globe', 'purple'], proxy: ['router', 'purple'], nas: ['database', 'coral'], pbs: ['disc', 'coral'], apps: ['box', 'blue'], watch: ['link', 'blue'], energy: ['bolt', 'amber'] }
/** What a run did. */
export const runLook = (action: string): Look => RUN[action] ?? TARGET[action.split('-')[0]] ?? ['activity', 'gray']

/** What an entry of the audit log is about. */
export const AUDIT_LOOK: Record<AuditArea, Look> = {
  run: ['activity', 'pink'], job: ['jobs', 'pink'], machine: ['server', 'teal'], image: ['image', 'teal'], app: ['grid', 'blue'], module: ['modules', 'blue'], secret: ['key', 'blue'],
  network: ['network', 'purple'], connection: ['plug', 'gray'], backup: ['disc', 'coral'], settings: ['settings', 'gray'], account: ['users', 'gray'], login: ['user', 'gray'],
}

/** What a connection is for. */
export const connectionLook = (capabilities: string[]): Look =>
  TARGET[capabilities.includes('dns') ? 'dns' : capabilities.includes('proxy') ? 'proxy' : capabilities.includes('nas') ? 'nas' : capabilities.includes('backup') ? 'pbs' : capabilities.includes('apps') ? 'apps' : capabilities.includes('watch') ? 'watch' : capabilities.includes('energy') ? 'energy' : ''] ?? ['plug', 'gray']

export const CHANNEL_LOOK: Record<'discord' | 'telegram' | 'ntfy' | 'smtp' | 'webhook', Look> = { discord: ['users', 'purple'], telegram: ['mail', 'purple'], ntfy: ['bell', 'teal'], smtp: ['mail', 'blue'], webhook: ['link', 'coral'] }
