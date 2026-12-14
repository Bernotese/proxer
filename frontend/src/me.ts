import { createContext, useContext } from 'react'
import type { Me } from './types'

/** Who is logged in (GET /api/auth/me). null while loading or when auth is off and the call failed. */
export const MeContext = createContext<Me | null>(null)
export const useMe = () => useContext(MeContext)
/** Admins may manage users, tokens, settings and secret environments. Unknown (still loading) counts as no. */
export const isAdmin = (me: Me | null) => !!me?.admin
