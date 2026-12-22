import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup as html } from 'react-dom/server'
import { navFor } from '../nav'
import { AREA_HUE, connectionLook, LOGOS, ModIcon, OsLogo, runLook } from './looks'

describe('looks', () => {
  it('gives every area of the side bar a hue that no state uses', () => {
    const nav = navFor({ admin: true, limited: false })
    for (const a of [nav.home, ...nav.areas, nav.settings]) expect(['blue', 'teal', 'purple', 'coral', 'pink', 'gray'], a.id).toContain(AREA_HUE[a.id])
  })
  it('shows the logo of a module where Proxer may, else the icon of its category', () => {
    expect(html(<ModIcon m={{ id: 'restic-backup', category: 'backup', icon: '' }} />)).toContain('<img')
    expect(html(<ModIcon m={{ id: 'docker', category: 'containers', icon: '' }} />)).toContain('c-teal')
    expect(html(<OsLogo image="debian-13" />)).toContain('<img')
    expect(html(<OsLogo image="ubuntu-24.04" />)).toBe('')
  })
  it('knows a look for every run and connection, also for new ones', () => {
    expect(runLook('dns-apply')).toEqual(['globe', 'purple'])
    expect(runLook('something-new')).toEqual(['activity', 'gray'])
    expect(connectionLook(['nas'])[1]).toBe('coral')
    expect(connectionLook([])[0]).toBe('plug')
  })
  it('names the owner and the licence of every logo', () => {
    for (const l of Object.values(LOGOS)) expect(l.credit && l.licence && l.home).toBeTruthy()
  })
})
