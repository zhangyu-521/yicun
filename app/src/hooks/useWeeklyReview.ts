import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchCurrentWeeklyReviewRequest,
  fetchWeeklyReviewsRequest,
  generateWeeklyReviewCommentaryRequest,
  markWeeklyReviewSeenRequest,
} from '@/lib/api'
import { readableError } from '@/lib/errors'
import type { WeeklyReview, WeeklyReviewCommentary } from '@/types'

/**
 * 周末回顾的数据与已读状态。
 *
 * - 登录后加载 current + 往期列表；`visibilitychange` / `focus` / `online` 与每 60s 只轮询 current；
 *   一旦发现 current 的周次变化（跨周），立即补刷往期列表，保证上一周进入往期。
 * - 所有失败只静默写入 error（不弹 toast、不阻塞聊天 / 通知 / 推送）。
 * - 只有 current 有未读概念；历史周的 seenAt 不参与任何未读提示。
 * - 往期列表按接口原样返回（可能包含当前周）；展示层过滤掉 current.weekStart 后再截取 12 条。
 * - 周报点评独立于加载 / 已读：按 weekStart 维护请求状态与去重，成功只回填对应 review.commentary，
 *   失败只影响该周点评区，不影响周报内容、已读与切换。
 */

const POLL_INTERVAL_MS = 60_000
/** 往期最多展示 12 条；多取 1 条用于在接口把当前周也放进列表时仍能凑满 12 条往期。 */
export const WEEKLY_REVIEW_HISTORY_LIMIT = 13
export const WEEKLY_REVIEW_HISTORY_SHOW_LIMIT = 12

export interface WeeklyReviewActionResult {
  ok: boolean
  message?: string
}

export type WeeklyReviewCommentaryStatus = 'loading' | 'error' | 'ready'

/** 某一 weekStart 的点评请求状态；没有条目的周表示尚未请求。 */
export interface WeeklyReviewCommentaryState {
  status: WeeklyReviewCommentaryStatus
  /** 失败时的可读原因（仅内部排查用；界面上只展示「点评没有生成」）。 */
  error: string | null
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
  /**
   * 按 weekStart 记录的点评请求状态（loading / error / ready）。
   * 点评正文始终挂在对应 review.commentary 上，这里只承载请求态；按周取值，不会串周。
   */
  commentaryStates: Record<string, WeeklyReviewCommentaryState>
  /**
   * 确保某周点评可用：已有 commentary 直接返回（不重复 POST）；同周并发复用同一请求；
   * 默认每个 weekStart 只自动尝试一次，失败后需由「重试」传 retry:true（或周报数据变化）再次请求。
   */
  generateCommentary: (
    weekStart: string,
    options?: { retry?: boolean },
  ) => Promise<WeeklyReviewCommentary | null>
}

/**
 * 点评只依据周报的确定性数据（与后端指纹输入对应，不含内部指纹 / 已读时间）。
 * 用来判断本地保留的点评是否仍对应当前周报；数据变了就让旧点评失效并允许重新生成。
 */
function commentarySignature(review: WeeklyReview): string {
  return JSON.stringify({
    summary: review.summary,
    expense: review.expense,
    exercise: review.exercise,
    sleep: review.sleep,
    workLog: review.workLog,
    otherKinds: review.otherKinds,
    goals: review.goals ?? [],
  })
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
  const [commentaryStates, setCommentaryStates] = useState<Record<string, WeeklyReviewCommentaryState>>({})

  const currentSeqRef = useRef(0)
  const historySeqRef = useRef(0)
  const pendingCurrentRef = useRef<Promise<boolean> | null>(null)
  const pendingHistoryRef = useRef<Promise<boolean> | null>(null)
  /** 记录上一次 current 的周次；undefined 表示尚未成功加载过（用于识别跨周）。 */
  const currentWeekRef = useRef<string | null | undefined>(undefined)
  /** 已在本会话成功标记已读的周：晚到的 GET 若仍带 seenAt=null，用它补齐，绝不把非空覆盖回 null。 */
  const seenLocallyRef = useRef(new Map<string, string>())
  const seenPromisesRef = useRef(new Map<string, Promise<WeeklyReviewActionResult>>())
  /** 点评请求的会话代次：token 变化 / 卸载后递增，晚到的旧响应不再写状态（防串账号 / 防卸载后更新）。 */
  const commentaryEpochRef = useRef(0)
  /** 已自动尝试过点评的周（每个 weekStart 一次）；数据变化使其失效时会移除，允许重新生成。 */
  const commentaryAutoRef = useRef(new Set<string>())
  /** 同周在途点评请求：自动请求 / 重试 / 重复打开共用同一个 Promise。 */
  const commentaryInFlightRef = useRef(new Map<string, Promise<WeeklyReviewCommentary | null>>())
  /** 本地已知点评 + 生成时的周报数据签名；仅用于展示与失效判断，不是周报数据源。 */
  const commentaryCacheRef = useRef(new Map<string, { commentary: WeeklyReviewCommentary; signature: string }>())
  const reviewSignatureRef = useRef(new Map<string, string>())

  const applyLocalSeen = useCallback((review: WeeklyReview): WeeklyReview => {
    if (review.seenAt) {
      seenLocallyRef.current.set(review.weekStart, review.seenAt)
      return review
    }
    const localSeenAt = seenLocallyRef.current.get(review.weekStart)
    return localSeenAt ? { ...review, seenAt: localSeenAt } : review
  }, [])

  /**
   * 合并服务端周报与本地点评：
   * - 服务端带了有效点评 → 以服务端为准并缓存；
   * - 服务端没带点评但周报数据签名与本地缓存一致 → 保留本地点评
   *   （如 fallback 不落库、或在途已读 / 刷新响应快照早于点评生成）；
   * - 数据签名变化 → 旧点评失效，清缓存并允许该周再次自动生成。
   */
  const reconcileCommentary = useCallback((review: WeeklyReview): WeeklyReview => {
    const signature = commentarySignature(review)
    reviewSignatureRef.current.set(review.weekStart, signature)
    if (review.commentary?.text) {
      commentaryCacheRef.current.set(review.weekStart, { commentary: review.commentary, signature })
      return review
    }
    const cached = commentaryCacheRef.current.get(review.weekStart)
    if (!cached) return review
    if (cached.signature === signature) {
      return { ...review, commentary: cached.commentary }
    }
    commentaryCacheRef.current.delete(review.weekStart)
    commentaryAutoRef.current.delete(review.weekStart)
    return review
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
        setReviews(list.map((item) => reconcileCommentary(applyLocalSeen(item))))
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
  }, [token, applyLocalSeen, reconcileCommentary])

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
        const next = review ? reconcileCommentary(applyLocalSeen(review)) : null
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
  }, [token, applyLocalSeen, loadHistory, reconcileCommentary])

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
        // 已读响应是并发快照：用同一套合并规则保住已经拿到的点评（同周数据签名一致时）。
        const reconciled = reconcileCommentary(updated)
        const seenAt = reconciled.seenAt ?? new Date().toISOString()
        const seen: WeeklyReview = { ...reconciled, seenAt }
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
  }, [token, reconcileCommentary])

  /**
   * 生成 / 读取某周点评：
   * - 本地已有同周点评：直接返回，不重复 POST（含关闭重开、切回已生成的历史周）；
   * - 同周在途：复用同一 Promise（自动请求与重试不会并发重复提交）；
   * - 默认每个 weekStart 只自动请求一次；「重试」传 retry:true 可绕过该限制；
   * - 成功只更新对应 weekStart 的 commentary，不动已读 / 加载 / 往期列表结构；
   * - 失败只写该周 error 状态，周报内容、已读与切换不受影响；
   * - token 变化或卸载后晚到的结果被忽略（epoch 校验）。
   */
  const generateCommentary = useCallback(async (
    weekStart: string,
    options: { retry?: boolean } = {},
  ): Promise<WeeklyReviewCommentary | null> => {
    if (!token) return null
    const cached = commentaryCacheRef.current.get(weekStart)
    if (cached?.commentary.text) return cached.commentary
    const pending = commentaryInFlightRef.current.get(weekStart)
    if (pending) return pending
    if (!options.retry && commentaryAutoRef.current.has(weekStart)) return null
    commentaryAutoRef.current.add(weekStart)
    const epoch = commentaryEpochRef.current
    // 以发起请求时的周报数据签名缓存结果：若期间周报数据变了，下一次 reconcile 会让旧点评失效。
    const signature = reviewSignatureRef.current.get(weekStart) ?? ''
    setCommentaryStates((prev) => ({ ...prev, [weekStart]: { status: 'loading', error: null } }))
    const run = async (): Promise<WeeklyReviewCommentary | null> => {
      try {
        const commentary = await generateWeeklyReviewCommentaryRequest(token, weekStart)
        if (epoch !== commentaryEpochRef.current) return commentary
        commentaryCacheRef.current.set(weekStart, { commentary, signature })
        setCommentaryStates((prev) => ({ ...prev, [weekStart]: { status: 'ready', error: null } }))
        // 只按 weekStart 精准回填：A 周的结果绝不会挂到 B 周上。
        setCurrent((prev) => (prev && prev.weekStart === weekStart ? { ...prev, commentary } : prev))
        setReviews((prev) => prev.map((item) => (item.weekStart === weekStart ? { ...item, commentary } : item)))
        return commentary
      } catch (reason) {
        if (epoch === commentaryEpochRef.current) {
          setCommentaryStates((prev) => ({
            ...prev,
            [weekStart]: { status: 'error', error: readableError(reason, '点评没有生成，请稍后重试。') },
          }))
        }
        return null
      } finally {
        // 仅清理本代次的在途记录；旧代次的 finally 不能删掉新会话同周的请求。
        if (epoch === commentaryEpochRef.current) commentaryInFlightRef.current.delete(weekStart)
      }
    }
    const promise = run()
    commentaryInFlightRef.current.set(weekStart, promise)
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
    commentaryEpochRef.current += 1
    commentaryAutoRef.current.clear()
    commentaryInFlightRef.current.clear()
    commentaryCacheRef.current.clear()
    reviewSignatureRef.current.clear()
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
    setCommentaryStates({})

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
      // 卸载 / token 变化：让在途点评响应失效，不再写状态。
      // （在途表由下一次 effect 开头或 GC 清理；旧请求的 finally 因代次不符不会误删新请求。）
      commentaryEpochRef.current += 1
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
    commentaryStates,
    generateCommentary,
  }
}
