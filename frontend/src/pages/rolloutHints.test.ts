import { describe, expect, it } from 'vitest'
import { skipHints, startLabel } from './rolloutHints'

const none = { destroy: false, replace: false }

describe('skipHints', () => {
  it('says a skipped destroy leaves the VM and does not fail the run', () => {
    for (const action of ['apply', 'deploy'] as const) {
      const hints = skipHints(action, ['old01 (#101)'], [], none)
      expect(hints).toHaveLength(1)
      expect(hints[0]).toContain('old01 (#101) is left as it is')
      expect(hints[0]).toContain('does not fail')
      expect(hints[0]).not.toContain('replaced')
    }
  })

  it('says a skipped replacement fails an apply', () => {
    const hints = skipHints('apply', [], ['web01 (#102)'], none)
    expect(hints).toEqual(['Without the tick web01 (#102) is not replaced and the run fails: the other changes on Proxmox are still made, but the spec is not applied for it.'])
  })

  it('says a skipped replacement fails a deploy and drops the configuration', () => {
    const hints = skipHints('deploy', [], ['web01', 'db01'], none)
    expect(hints).toHaveLength(1)
    expect(hints[0]).toContain('web01, db01 are not replaced and the run fails')
    expect(hints[0]).toContain('no software is installed or configured on any machine')
  })

  it('describes destroy and replace on their own in a mixed plan', () => {
    for (const action of ['apply', 'deploy'] as const) {
      const hints = skipHints(action, ['old01', 'old02'], ['web01'], none)
      expect(hints).toHaveLength(2)
      expect(hints[0]).toContain('old01, old02 are left as they are')
      expect(hints[1]).toContain('web01 is not replaced and the run fails')
    }
  })

  it('drops the line of a kind that is ticked', () => {
    expect(skipHints('deploy', ['old01'], ['web01'], { destroy: true, replace: false })).toHaveLength(1)
    expect(skipHints('deploy', ['old01'], ['web01'], { destroy: true, replace: false })[0]).toContain('web01')
    expect(skipHints('deploy', ['old01'], ['web01'], { destroy: false, replace: true })[0]).toContain('old01')
    expect(skipHints('deploy', ['old01'], ['web01'], { destroy: true, replace: true })).toEqual([])
  })

  it('has nothing to say for actions that do not touch Proxmox', () => {
    for (const action of ['configure', 'check', 'drift'] as const) {
      expect(skipHints(action, ['old01'], ['web01'], none)).toEqual([])
    }
  })
})

describe('startLabel', () => {
  it('names the machine for what runs on one machine', () => {
    expect(startLabel('deploy', 'Deploy', 'web01', 4)).toBe('Deploy web01')
    expect(startLabel('configure', 'Configure', 'nas01', null)).toBe('Configure nas01')
  })
  it('names the whole inventory for a drift check started from one machine', () => {
    expect(startLabel('drift', 'Check drift', 'web01', 12)).toBe('Check drift on all 12 machines')
    expect(startLabel('drift', 'Check drift', 'web01', null)).toBe('Check drift on all machines')
    expect(startLabel('drift', 'Check drift', 'web01')).toBe('Check drift on all machines')
    expect(startLabel('drift', 'Check drift', 'web01', 1)).toBe('Check drift on all machines')
  })
  it('keeps the verb on the fleet page', () => {
    expect(startLabel('drift', 'Check drift', undefined, 12)).toBe('Check drift')
    expect(startLabel('apply', 'Apply')).toBe('Apply')
  })
})
