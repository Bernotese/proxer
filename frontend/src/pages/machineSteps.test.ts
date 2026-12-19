import { describe, expect, it } from 'vitest'
import { emptyVM } from '../types'
import { gb, NAME_OK, SIZES, sizeOf, STEPS } from './machineSteps'

describe('machine steps', () => {
  it('has four steps that end with the review', () => {
    expect(STEPS.map(([id]) => id)).toEqual(['basics', 'network', 'modules', 'review'])
  })

  it.each([['web-01', true], ['a', true], ['Web', false], ['1web', false], ['web-', false], ['web_01', false], ['', false], ['a'.repeat(63), true], ['a'.repeat(64), false]])(
    'name %s valid: %s', (name, ok) => expect(NAME_OK.test(name)).toBe(ok),
  )

  it('finds the size a machine matches', () => {
    for (const z of SIZES) {
      const vm = { ...emptyVM(), cores: z.cores, memory_mb: z.memory_mb }
      vm.disk = { ...vm.disk, size_gb: z.disk_gb }
      expect(sizeOf(vm)?.id).toBe(z.id)
    }
    const odd = { ...emptyVM(), cores: 3 }
    expect(sizeOf(odd)).toBeUndefined()
  })

  it('shows memory in GB', () => {
    expect(gb(2048)).toBe('2 GB')
    expect(gb(512)).toBe('0.5 GB')
  })
})
