import { createContext, useContext } from 'react'
import type { Me } from './types'

/** Who is logged in (GET /api/auth/me). null while loading or when auth is off and the call failed. */
export const MeContext = createContext<Me | null>(null)
export const useMe = () => useContext(MeContext)

/**
 * What the signed-in user may do, for hiding or disabling write actions (the API enforces it anyway).
 * `canWrite`: operators and admins; unknown (still loading) counts as yes, so buttons do not flicker.
 * `admin`: may manage users, tokens, settings and secret environments; unknown counts as no.
 */
export function useRole() {
  const me = useMe()
  const canWrite = !me || (me.scope !== 'read' && me.scope !== 'secrets')
  return { me, canWrite, admin: !!me?.admin, role: me?.role ?? me?.scope ?? '' }
}
