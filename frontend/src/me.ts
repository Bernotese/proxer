import { createContext, useContext } from 'react'
import type { MachineRight, Me } from './types'

/** Who is logged in (GET /api/auth/me). null while loading or when auth is off and the call failed. */
export const MeContext = createContext<Me | null>(null)
export const useMe = () => useContext(MeContext)

/**
 * What the signed-in user may do, for hiding or disabling write actions (the API enforces it anyway).
 * `canWrite`: operators and admins; unknown (still loading) counts as yes, so buttons do not flicker.
 * `admin`: may manage users, tokens, settings and secret environments; unknown counts as no.
 * `limited`: reaches the machines of their groups only (access.py). `canWrite` is then no, since everything
 * that is not one machine belongs to all of them; ask `can(machine)` for a machine and `canOn(machines)` for a run.
 */
export function useRole() {
  const me = useMe()
  const writes = !me || (me.scope !== 'read' && me.scope !== 'secrets')
  const own = me?.machines ?? null
  const can = (machine: string | undefined, right: MachineRight = 'run') =>
    writes && (!own || (!!machine && !!own[machine]?.includes(right)))
  const canOn = (machines: string[] | null | undefined) => writes && (!own || (!!machines?.length && machines.every((n) => can(n))))
  return { me, canWrite: writes && !own, writes, can, canOn, limited: !!own, admin: !!me?.admin, role: me?.role ?? me?.scope ?? '' }
}
