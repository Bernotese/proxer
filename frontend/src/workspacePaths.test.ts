import { expect, it } from 'vitest'
import { codeHref, editorOf, fileHistoryHref } from './workspacePaths'

it('knows the page that edits a file of the workspace', () => {
  expect(editorOf('vms/web01.yaml')).toEqual({ href: '#/vms/web01', label: 'machine web01' })
  expect(editorOf('hosts/nas.yaml')?.href).toBe('#/hosts/nas')
  expect(editorOf('jobs/nightly.yaml')?.href).toBe('#/jobs/def/nightly/edit')
  expect(editorOf('modules/nginx/templates/site.conf.j2')?.href).toBe('#/modules/nginx')
  expect(editorOf('baseline.yaml')?.href).toBe('#/modules/~baseline')
  expect(editorOf('proxer.yaml')?.href).toBe('#/settings')
  expect(editorOf('AGENTS.md')).toBeNull()
  expect(editorOf('vms/sub/web01.yaml')).toBeNull()
})

it('keeps the folders of a path in an address', () => {
  expect(codeHref('modules/nginx/files/a b.conf')).toBe('#/code/modules/nginx/files/a%20b.conf')
  expect(fileHistoryHref('vms/web01.yaml')).toBe('#/history/file/vms/web01.yaml')
})
