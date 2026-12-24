import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchCurrentWeeklyReviewRequest,
  fetchWeeklyReviewsRequest,
  markWeeklyReviewSeenRequest,
} from '@/lib/api'
import { readableError } from '@/lib/errors'
import type { WeeklyReview } from '@/types'

/**
 * 周末回顾的数据与已读状态。
 *
 * - 登录后加载 current + 往期列表；`visibilitychange` / `focus` / `online` 与每 60s 只轮询 current；
 *   一旦发现 current 的周次变化（跨周），立即补刷往期列表，保证上一周进入往期。
 * - 所有失败只静默写入 error（不弹 toast、不阻塞聊天 / 通知 / 推送）。
 * - 只有 current 有未读概念；历史周的 seenAt 不参与任何未读提示。
 * - 往期列表按接口原样返回（可能包含当前周）；展示层过滤掉 current.weekStart 后再截取 12 条。
 */

const POLL_INTERVAL_MS = 60_000
/** 往期最多展示 12 条；多取 1 条用于在接口把当前周也放进列表时仍能凑满 12 条往期。 */
export const WEEKLY_REVIEW_HISTORY_LIMIT = 13
export const WEEKLY_REVIEW_HISTORY_SHOW_LIMIT = 12

export interface WeeklyReviewActionResult {
  ok: boolean
  message?: string
}

export interface UseWeeklyReviewResult {
  current: WeeklyReview | null
  /** 接口返回的最近有记录周（新→旧，可能包含当前周）。 */
  reviews: WeeklyReview[]
  /** 首次加载 current 中（且还没 loaded）。 */
  loading: boolean
  /** current 至少成功加载过一次。 */
  loaded: boolean
  /** 最近一次 current 请求的可读错误；成功后清空。 */
  error: string | null
  /** 显式 refresh 进行中。 */
  refreshing: boolean
  historyLoading: boolean
  historyLoaded: boolean
  historyRefreshing: boolean
  historyError: string | null
  /** 仅当前回顾未读（seenAt == null）。 */
  hasUnread: boolean
  /** 标记已读失败的可读提示；下一次尝试时清空。 */
  markSeenError: string | null
  refresh: () => Promise<void>
  refreshHistory: () => Promise<void>
  markSeen: (weekStart: string) => Promise<WeeklyReviewActionResult>
}

export function useWeeklyReview(token: string | null): UseWeeklyReviewResult {
  const [current, setCurrent] = useState<WeeklyReview | null>(null)
  const [reviews, setReviews] = useState<WeeklyReview[]>([])
  const [loading, setLoading] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [historyLoading, setHistoryLoading] = useState(false)
  const [historyLoaded, setHistoryLoaded] = useState(false)
  const [historyRefreshing, setHistoryRefreshing] = useState(false)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [markSeenError, setMarkSeenError] = useState<string | null>(null)

  const currentSeqRef = useRef(0)
  const historySeqRef = useRef(0)
  const pendingCurrentRef = useRef<Promise<boolean> | null>(null)
  const pendingHistoryRef = useRef<Promise<boolean> | null>(null)
  /** 记录上一次 current 的周次；undefined 表示尚未成功加载过（用于识别跨周）。 */
  const currentWeekRef = useRef<string | null | undefined>(undefined)
  /** 已在本会话成功标记已读的周：晚到的 GET 若仍带 seenAt=null，用它补齐，绝不把非空覆盖回 null。 */
  const seenLocallyRef = useRef(new Map<string, string>())
  const seenPromisesRef = useRef(new Map<string, Promise<WeeklyReviewActionResult>>())

  const applyLocalSeen = useCallback((review: WeeklyReview): WeeklyReview => {
    if (review.seenAt) {
      seenLocallyRef.current.set(review.weekStart, review.seenAt)
      return review
    }
    const localSeenAt = seenLocallyRef.current.get(review.weekStart)
    return localSeenAt ? { ...review, seenAt: localSeenAt } : review
  }, [])

  const loadHistory = useCallback((mode: 'initial' | 'refresh'): Promise<boolean> => {
    if (!token) return Promise.resolve(false)
    const pending = pendingHistoryRef.current
    if (pending) return pending
    const seq = ++historySeqRef.current
    if (mode === 'initial') setHistoryLoading(true)
    else setHistoryRefreshing(true)
    setHistoryError(null)
    const run = async (): Promise<boolean> => {
      try {
        const list = await fetchWeeklyReviewsRequest(token, WEEKLY_REVIEW_HISTORY_LIMIT)
        if (seq !== historySeqRef.current) return false
        // 与 current 一样补齐本地已读：历史响应若晚于 POST seen 返回，也不能把 seenAt 写回 null。
        setReviews(list.map(applyLocalSeen))
        setHistoryLoaded(true)
        setHistoryError(null)
        return true
      } catch (reason) {
        if (seq !== historySeqRef.current) return false
        // 保留上一次已知的往期列表，只给出可读错误与重试入口。
        setHistoryError(readableError(reason, '往期回顾暂时没有加载出来，请稍后重试。'))
        return false
      } finally {
        if (seq === historySeqRef.current) {
          pendingHistoryRef.current = null
          if (mode === 'initial') setHistoryLoading(false)
          else setHistoryRefreshing(false)
        }
      }
    }
    const promise = run()
    pendingHistoryRef.current = promise
    return promise
  }, [token, applyLocalSeen])

  const loadCurrent = useCallback((mode: 'initial' | 'refresh' | 'poll'): Promise<boolean> => {
    if (!token) return Promise.resolve(false)
    // 同一时刻只保留一个 current 请求：轮询 / focus / 打开面板都用最新结果，避免旧响应反超。
    const pending = pendingCurrentRef.current
    if (pending) return pending
    const seq = ++currentSeqRef.current
    if (mode === 'initial') setLoading(true)
    else if (mode === 'refresh') setRefreshing(true)
    if (mode !== 'poll') setError(null)
    const run = async (): Promise<boolean> => {
      try {
        const review = await fetchCurrentWeeklyReviewRequest(token)
        if (seq !== currentSeqRef.current) return false
        // 在途 GET 可能晚于 POST seen 返回：用本地已读记录补齐，绝不把非空 seenAt 覆盖回 null。
        const next = review ? applyLocalSeen(review) : null
        const previousWeek = currentWeekRef.current
        const nextWeek = next?.weekStart ?? null
        currentWeekRef.current = nextWeek
        setCurrent(next)
        setLoaded(true)
        setError(null)
        // 跨周（含空周 ↔ 有数据周）后上一周应进入往期：顺带刷新 history。
        if (previousWeek !== undefined && previousWeek !== nextWeek) {
          void loadHistory('refresh')
        }
        return true
      } catch (reason) {
        if (seq !== currentSeqRef.current) return false
        setError(readableError(reason, '上周回顾暂时没有加载出来，请稍后重试。'))
        return false
      } finally {
        if (seq === currentSeqRef.current) {
          pendingCurrentRef.current = null
          if (mode === 'initial') setLoading(false)
          else if (mode === 'refresh') setRefreshing(false)
        }
      }
    }
    const promise = run()
    pendingCurrentRef.current = promise
    return promise
  }, [token, applyLocalSeen, loadHistory])

  const refresh = useCallback(async (): Promise<void> => {
    if (!token) return
    await Promise.all([loadCurrent('refresh'), loadHistory('refresh')])
  }, [token, loadCurrent, loadHistory])

  const refreshHistory = useCallback(async (): Promise<void> => {
    if (!token) return
    await loadHistory('refresh')
  }, [token, loadHistory])

  /** 标记已读：幂等、并发去重；只有 POST 成功后才更新本地，失败保留未读。 */
  const markSeen = useCallback(async (weekStart: string): Promise<WeeklyReviewActionResult> => {
    if (!token) return { ok: false, message: '请先登录后再查看回顾。' }
    const existing = seenPromisesRef.current.get(weekStart)
    if (existing) return existing
    setMarkSeenError(null)
    const run = async (): Promise<WeeklyReviewActionResult> => {
      try {
        const updated = await markWeeklyReviewSeenRequest(token, weekStart)
        const seenAt = updated.seenAt ?? new Date().toISOString()
        const seen: WeeklyReview = { ...updated, seenAt }
        seenLocallyRef.current.set(weekStart, seenAt)
        setCurrent((prev) => (prev && prev.weekStart === weekStart ? { ...prev, ...seen } : prev))
        setReviews((prev) => prev.map((item) => (item.weekStart === weekStart ? { ...item, ...seen } : item)))
        setMarkSeenError(null)
        return { ok: true }
      } catch (reason) {
        const message = readableError(reason, '已读状态没有同步成功，下次打开时会再试一次。')
        setMarkSeenError(message)
        return { ok: false, message }
      } finally {
        seenPromisesRef.current.delete(weekStart)
      }
    }
    const promise = run()
    seenPromisesRef.current.set(weekStart, promise)
    return promise
  }, [token])

  // 登录后加载 + 每 60s 轮询 current；页面可见 / 重新聚焦 / 恢复联网时补拉 current。
  // token 变化或卸载时让所有旧请求失效并清空上一账号的回顾。
  useEffect(() => {
    currentSeqRef.current += 1
    historySeqRef.current += 1
    pendingCurrentRef.current = null
    pendingHistoryRef.current = null
    currentWeekRef.current = undefined
    seenLocallyRef.current.clear()
    seenPromisesRef.current.clear()
    setCurrent(null)
    setReviews([])
    setLoading(false)
    setLoaded(false)
    setError(null)
    setRefreshing(false)
    setHistoryLoading(false)
    setHistoryLoaded(false)
    setHistoryRefreshing(false)
    setHistoryError(null)
    setMarkSeenError(null)

    if (!token) return

    void loadCurrent('initial')
    void loadHistory('initial')

    const pollCurrent = () => {
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return
      if (typeof navigator !== 'undefined' && navigator.onLine === false) return
      void loadCurrent('poll')
    }
    const timer = window.setInterval(pollCurrent, POLL_INTERVAL_MS)
    const onVisibility = () => {
      if (document.visibilityState === 'visible') void loadCurrent('poll')
    }
    const onFocus = () => { void loadCurrent('poll') }
    const onOnline = () => { void loadCurrent('poll') }

    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('focus', onFocus)
    window.addEventListener('online', onOnline)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('online', onOnline)
      currentSeqRef.current += 1
      historySeqRef.current += 1
      pendingCurrentRef.current = null
      pendingHistoryRef.current = null
    }
  }, [token, loadCurrent, loadHistory])

  return {
    current,
    reviews,
    loading,
    loaded,
    error,
    refreshing,
    historyLoading,
    historyLoaded,
    historyRefreshing,
    historyError,
    hasUnread: current !== null && !current.seenAt,
    markSeenError,
    refresh,
    refreshHistory,
    markSeen,
  }
}
