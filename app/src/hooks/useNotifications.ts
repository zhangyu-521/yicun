import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchNotificationsRequest,
  markNotificationReadRequest,
} from '@/lib/api'
import { isRecord, normalizeNotification } from '@/lib/normalize'
import { readableError } from '@/lib/errors'
import type { NotificationView } from '@/types'

const POLL_INTERVAL_MS = 60_000

export interface NotificationReadResult {
  ok: boolean
  message?: string
}

export function isUnreadNotification(notification: NotificationView): boolean {
  return notification.status === 'sent'
}

export function useNotifications(token: string | null) {
  const [notifications, setNotifications] = useState<NotificationView[]>([])
  const [unreadCount, setUnreadCount] = useState(0)
  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)

  const seqRef = useRef(0)
  const readPromisesRef = useRef(new Map<string, Promise<NotificationReadResult>>())

  const load = useCallback(async (mode: 'initial' | 'refresh' | 'poll'): Promise<boolean> => {
    if (!token) return false
    const seq = ++seqRef.current
    if (mode === 'initial') setLoading(true)
    if (mode === 'refresh') setRefreshing(true)
    if (mode !== 'poll') setError(null)
    try {
      const feed = await fetchNotificationsRequest(token, 20)
      if (seq !== seqRef.current) return false
      setNotifications(feed.notifications)
      setUnreadCount(feed.unreadCount)
      setLoaded(true)
      setError(null)
      return true
    } catch (reason) {
      if (seq !== seqRef.current) return false
      // 失败时保留上一次已知列表与未读数，不假装刷新成功；界面会明确显示错误。
      setError(readableError(reason, '通知列表暂时没有刷新成功，请稍后重试。'))
      return false
    } finally {
      if (seq === seqRef.current) {
        if (mode === 'initial') setLoading(false)
        if (mode === 'refresh') setRefreshing(false)
      }
    }
  }, [token])

  const refresh = useCallback(() => load('refresh'), [load])

  // 首次加载 + 60 秒轮询；只在已登录、页面可见且在线时拉取；退出/卸载即停止。
  useEffect(() => {
    if (!token) return
    const readPromises = readPromisesRef.current
    void load('initial')

    const poll = () => {
      if (document.visibilityState !== 'visible') return
      if (typeof navigator !== 'undefined' && navigator.onLine === false) return
      void load('poll')
    }
    const timer = window.setInterval(poll, POLL_INTERVAL_MS)
    const onVisible = () => {
      if (document.visibilityState === 'visible') poll()
    }
    const onOnline = () => poll()
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('online', onOnline)
    window.addEventListener('focus', poll)

    return () => {
      seqRef.current += 1
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('online', onOnline)
      window.removeEventListener('focus', poll)
      readPromises.clear()
    }
  }, [token, load])

  // 账号切换/退出时清空上一账号的通知，避免短暂显示他人内容。
  useEffect(() => {
    if (token) return
    seqRef.current += 1
    readPromisesRef.current.clear()
    setNotifications([])
    setUnreadCount(0)
    setLoading(false)
    setRefreshing(false)
    setError(null)
    setLoaded(false)
  }, [token])

  /** 标记已读：成功后先本地更新并重新拉取未读数；失败返回可读错误，不假装成功。 */
  async function markRead(id: string): Promise<NotificationReadResult> {
    if (!token) return { ok: false, message: '请先登录后再查看通知。' }
    const existing = readPromisesRef.current.get(id)
    if (existing) return existing

    const promise = (async (): Promise<NotificationReadResult> => {
      const wasUnread = notifications.some((item) => item.id === id && isUnreadNotification(item))
      try {
        const data = await markNotificationReadRequest(token, id)
        const updated = isRecord(data.notification) ? normalizeNotification(data.notification) : null
        setNotifications((prev) => prev.map((item) => {
          if (item.id !== id) return item
          if (updated) return { ...updated, status: updated.status || 'read' }
          return { ...item, status: 'read', readAt: item.readAt ?? new Date().toISOString() }
        }))
        if (wasUnread) setUnreadCount((count) => Math.max(0, count - 1))
        // 以服务端列表刷新未读数与各条状态；刷新失败不推翻已成功的“标已读”。
        await load('refresh')
        return { ok: true }
      } catch (reason) {
        return { ok: false, message: readableError(reason, '标记已读没有成功，请稍后重试。') }
      } finally {
        readPromisesRef.current.delete(id)
      }
    })()
    readPromisesRef.current.set(id, promise)
    return promise
  }

  return {
    notifications,
    unreadCount,
    loading,
    refreshing,
    loaded,
    error,
    refresh,
    markRead,
  }
}
