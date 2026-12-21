import { describe, expect, it } from 'vitest'
import { inSubnet, subnetOf } from './subnets'

describe('inSubnet', () => {
  it('compares the network part', () => {
    expect(inSubnet('192.168.1.50/24', '192.168.1.0/24')).toBe(true)
    expect(inSubnet('192.168.2.50', '192.168.1.0/24')).toBe(false)
    expect(inSubnet('10.3.255.1', '10.0.0.0/14')).toBe(true)
    expect(inSubnet('10.4.0.1', '10.0.0.0/14')).toBe(false)
    expect(inSubnet('200.1.1.1', '200.1.1.0/30')).toBe(true)
  })
  it('knows what is not an address', () => {
    for (const x of ['', null, undefined, '192.168.1', '192.168.1.300']) expect(inSubnet(x, '0.0.0.0/8')).toBe(false)
  })
})

it('finds the subnet of an address', () => {
  const subnets = [{ cidr: '10.0.0.0/24' }, { cidr: '192.168.1.0/24' }]
  expect(subnetOf('192.168.1.7/24', subnets)).toBe(subnets[1])
  expect(subnetOf('172.16.0.1/24', subnets)).toBeUndefined()
})
