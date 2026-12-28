import { describe, expect, it } from 'vitest'
import { driftReach, rollLabel, skipHints } from './rolloutHints'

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
    expect(hints[0]).toContain('the other machines get their software, but none is installed or configured on them')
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

describe('the labels', () => {
  it('name the machine, and what a rollout is kept to', () => {
    expect(rollLabel()).toBe('Roll out')
    expect(rollLabel('web01')).toBe('Roll out web01')
    expect(rollLabel('web01', 'Software only')).toBe('Roll out web01: software only')
    expect(rollLabel(undefined, 'Infrastructure only')).toBe('Roll out: infrastructure only')
  })
  it('name the whole inventory for a drift check', () => {
    expect(driftReach(12)).toBe('all 12 machines')
    expect(driftReach(null)).toBe('all machines')
    expect(driftReach(1)).toBe('all machines')
  })
})
