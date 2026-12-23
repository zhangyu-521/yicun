import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { loginRequest, registerRequest, setUnauthorizedHandler } from '@/lib/api'
import type { AuthSession } from '@/types'

const AUTH_KEY = 'yicun.auth-session.v1'

function loadSession(): AuthSession | null {
  try {
    const raw = localStorage.getItem(AUTH_KEY)
    if (!raw) return null
    const session = JSON.parse(raw) as AuthSession
    if (!session.token || !session.user?.id || !Number.isFinite(Date.parse(session.expiresAt)) || Date.parse(session.expiresAt) <= Date.now()) {
      localStorage.removeItem(AUTH_KEY)
      return null
    }
    return session
  } catch {
    localStorage.removeItem(AUTH_KEY)
    return null
  }
}

interface AuthContextValue {
  session: AuthSession | null
  login: (username: string, password: string) => Promise<void>
  register: (username: string, password: string, displayName: string) => Promise<void>
  logout: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(loadSession)

  const saveSession = useCallback((next: AuthSession) => {
    localStorage.setItem(AUTH_KEY, JSON.stringify(next))
    setSession(next)
  }, [])

  const login = useCallback(async (username: string, password: string) => {
    saveSession(await loginRequest(username, password))
  }, [saveSession])

  const register = useCallback(async (username: string, password: string, displayName: string) => {
    saveSession(await registerRequest(username, password, displayName))
  }, [saveSession])

  const logout = useCallback(() => {
    localStorage.removeItem(AUTH_KEY)
    setSession(null)
  }, [])

  // 带 token 的任意 API 返回 401：清会话并提示重新登录。
  useEffect(() => setUnauthorizedHandler(() => {
    localStorage.removeItem(AUTH_KEY)
    setSession(null)
    toast.error('登录状态已失效，请重新登录。')
  }), [])

  useEffect(() => {
    if (!session) return
    const remaining = Date.parse(session.expiresAt) - Date.now()
    const timer = window.setTimeout(() => {
      logout()
      toast.message('登录已过期，请重新登录。')
    }, Math.max(0, Math.min(remaining, 2_147_483_647)))
    return () => window.clearTimeout(timer)
  }, [session, logout])

  const value = useMemo(() => ({ session, login, register, logout }), [session, login, register, logout])
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

// Provider and hook intentionally share the authentication module.
// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside AuthProvider')
  return context
}
