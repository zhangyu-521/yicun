import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { ApiError, createAddressRequest, deleteAddressRequest, listAddressesRequest, updateAddressRequest } from '@/lib/api'
import { useApp } from '@/store/AppContext'
import { useAuth } from '@/store/AuthContext'
import type { AddressDraft, AddressEntry } from '@/types'

type AddressStatus = 'idle' | 'loading' | 'ready' | 'error'

interface AddressContextValue {
  addresses: AddressEntry[]
  status: AddressStatus
  error: string
  saving: boolean
  migrating: boolean
  legacyCount: number
  migrationDismissed: boolean
  dismissMigration: () => void
  reloadAddresses: () => void
  saveAddress: (draft: AddressDraft, id?: string) => Promise<void>
  deleteAddress: (id: string) => Promise<void>
  migrateLocalAddresses: () => Promise<void>
}

const AddressContext = createContext<AddressContextValue | null>(null)

function cacheKey(userId: string) {
  return `yicun.address-cache.${userId}`
}

function readCache(userId: string): AddressEntry[] {
  try {
    const value = JSON.parse(localStorage.getItem(cacheKey(userId)) || '[]')
    return Array.isArray(value) ? value : []
  } catch {
    return []
  }
}

export function AddressProvider({ children }: { children: ReactNode }) {
  const { session, logout } = useAuth()
  const { state: localState, deleteAddress: deleteLegacyAddress } = useApp()
  const [addresses, setAddresses] = useState<AddressEntry[]>([])
  const [status, setStatus] = useState<AddressStatus>('idle')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [migrating, setMigrating] = useState(false)
  const [migrationDismissed, setMigrationDismissed] = useState(false)
  const [refreshKey, setRefreshKey] = useState(0)
  const token = session?.token
  const userId = session?.user.id

  useEffect(() => {
    let active = true
    if (!token || !userId) {
      setAddresses([])
      setStatus('idle')
      setError('')
      setMigrationDismissed(false)
      return () => { active = false }
    }

    const cached = readCache(userId)
    setAddresses(cached)
    setStatus('loading')
    setError('')
    setMigrationDismissed(false)

    listAddressesRequest(token)
      .then((remote) => {
        if (!active) return
        setAddresses(remote)
        setStatus('ready')
      })
      .catch((reason: unknown) => {
        if (!active) return
        if (reason instanceof ApiError && reason.status === 401) {
          logout()
          return
        }
        setStatus(cached.length > 0 ? 'ready' : 'error')
        setError(reason instanceof Error ? reason.message : '地址加载失败，请稍后重试。')
      })

    return () => { active = false }
  }, [token, userId, refreshKey, logout])

  useEffect(() => {
    if (userId && status === 'ready') {
      localStorage.setItem(cacheKey(userId), JSON.stringify(addresses))
    }
  }, [addresses, status, userId])

  const handleFailure = useCallback((reason: unknown) => {
    if (reason instanceof ApiError && reason.status === 401) logout()
    return reason instanceof Error ? reason.message : '操作失败，请稍后重试。'
  }, [logout])

  const saveAddress = useCallback(async (draft: AddressDraft, id?: string) => {
    if (!token) throw new Error('请先登录后再保存地址。')
    setSaving(true)
    setError('')
    try {
      if (id) {
        const updated = await updateAddressRequest(token, id, draft)
        setAddresses((current) => current.map((entry) => entry.id === id ? updated : entry))
      } else {
        const created = await createAddressRequest(token, draft)
        setAddresses((current) => [created, ...current])
      }
    } catch (reason) {
      const message = handleFailure(reason)
      setError(message)
      throw reason
    } finally {
      setSaving(false)
    }
  }, [token, handleFailure])

  const deleteAddress = useCallback(async (id: string) => {
    if (!token) throw new Error('请先登录后再删除地址。')
    setSaving(true)
    try {
      await deleteAddressRequest(token, id)
      setAddresses((current) => current.filter((entry) => entry.id !== id))
    } catch (reason) {
      const message = handleFailure(reason)
      setError(message)
      throw reason
    } finally {
      setSaving(false)
    }
  }, [token, handleFailure])

  const migrateLocalAddresses = useCallback(async () => {
    if (!token || migrating) return
    setMigrating(true)
    setError('')
    try {
      for (const entry of localState.addresses) {
        await createAddressRequest(token, {
          kind: entry.kind,
          name: entry.name,
          phone: entry.phone,
          address: entry.address,
          note: entry.note,
        }).then((created) => {
          setAddresses((current) => [created, ...current])
          deleteLegacyAddress(entry.id)
        })
      }
    } catch (reason) {
      const message = handleFailure(reason)
      setError(message)
      throw reason
    } finally {
      setMigrating(false)
    }
  }, [token, migrating, localState.addresses, deleteLegacyAddress, handleFailure])

  const reloadAddresses = useCallback(() => setRefreshKey((value) => value + 1), [])
  const dismissMigration = useCallback(() => setMigrationDismissed(true), [])

  const value = useMemo(() => ({
    addresses,
    status,
    error,
    saving,
    migrating,
    legacyCount: localState.addresses.length,
    migrationDismissed,
    dismissMigration,
    reloadAddresses,
    saveAddress,
    deleteAddress,
    migrateLocalAddresses,
  }), [addresses, status, error, saving, migrating, localState.addresses.length, migrationDismissed, dismissMigration, reloadAddresses, saveAddress, deleteAddress, migrateLocalAddresses])

  return <AddressContext.Provider value={value}>{children}</AddressContext.Provider>
}

// Provider and hook intentionally share the address data module.
// eslint-disable-next-line react-refresh/only-export-components
export function useAddresses() {
  const context = useContext(AddressContext)
  if (!context) throw new Error('useAddresses must be used inside AddressProvider')
  return context
}
