import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ApiError,
  fetchPushConfigRequest,
  isUnauthorizedError,
  subscribePushRequest,
  unsubscribePushRequest,
} from '@/lib/api'
import { readableError } from '@/lib/errors'
import { isRecord } from '@/lib/normalize'
import type { PushSubscriptionPayload } from '@/types'

/**
 * 浏览器提醒（Web Push）状态机。
 *
 *   loading              正在读取服务器配置 / 浏览器订阅（初始化或重试中）
 *   disabled             服务器未启用推送（enabled=false/publicKey=null）→ 仅站内提醒
 *   unsupported          浏览器缺少安全上下文 / Service Worker / PushManager / Notification
 *   ios_install_required iOS 未“添加到主屏幕”，Safari 标签页里不能订阅
 *   default              未授权（尚未弹过权限或用户关掉了弹窗）
 *   denied               浏览器已拒绝通知权限，需要到站点设置里恢复
 *   granted_unsubscribed 已授权但本机没有 push subscription
 *   subscribed           已订阅且已同步到服务端
 *   error                配置读取 / 权限请求 / 订阅 / 同步 / 退订失败；显示真实错误，绝不假装成功
 *
 * 约束：
 *   - 绝不自动调用 Notification.requestPermission()；只在 subscribe()（用户点击）里同步发起。
 *   - 初始化时若浏览器里已有本地订阅，会重新 POST 同步到当前账号（修复服务端丢行/换环境）；
 *     其他账号占用同一 endpoint 时后端返回 409 PUSH_ENDPOINT_CONFLICT，原样面向用户提示。
 *   - 401 / 过期自动登出不会删除本地订阅；下次登录会重新同步，换账号则显示冲突。
 *   - 显式退出登录由 ChatApp 先调用 unsubscribe({silent:true})（本地退订 + DELETE endpoint）。
 */
export type PushNotificationState =
  | 'loading'
  | 'disabled'
  | 'unsupported'
  | 'ios_install_required'
  | 'default'
  | 'denied'
  | 'granted_unsubscribed'
  | 'subscribed'
  | 'error'

export interface PushActionResult {
  ok: boolean
  message?: string
}

export interface UsePushNotificationsResult {
  state: PushNotificationState
  enabled: boolean
  supported: boolean
  busy: boolean
  error: string | null
  /** 本机是否已有 push subscription（同步失败时仍为 true，可据此提供“关闭本机提醒”）。 */
  hasSubscription: boolean
  subscribe: () => Promise<PushActionResult>
  unsubscribe: (options?: { silent?: boolean }) => Promise<PushActionResult>
  refresh: () => Promise<void>
}

const READY_TIMEOUT_MS = 8_000
// Chrome 在无法访问推送服务（例如 FCM 不可达）时 pushManager.subscribe() 可能无限挂起：
// 给订阅本身设上限，超时后暴露可读错误并恢复“未开启”状态，绝不一直卡在“正在开启…”。
// 15s 足够覆盖正常的推送服务握手；stale 旧订阅重订那次也走同一个上限。
const SUBSCRIBE_TIMEOUT_MS = 15_000
const SUBSCRIBE_TIMEOUT_MESSAGE =
  '浏览器推送服务连接超时，可能是当前网络无法访问浏览器推送服务。请重试，或换用 Edge / Safari（iPhone 需添加到主屏幕）。'
// 退出登录是 best-effort：Service Worker 一直没就绪时不能把用户卡在登录态。
const LOGOUT_READY_TIMEOUT_MS = 1_500

const CONFLICT_MESSAGE = '该浏览器已绑定其他账号，请先用原账号关闭浏览器提醒，或清除本站数据后再试。'
const LIMIT_MESSAGE = '浏览器提醒设备数已达上限，请先在本账号其他设备关闭提醒或等待旧订阅失效后再试。'
const NOT_CONFIGURED_MESSAGE = '服务器尚未启用浏览器推送，当前仅支持站内提醒。'

export function urlBase64ToUint8Array(base64String: string): Uint8Array<ArrayBuffer> {
  const normalized = base64String.trim().replace(/\s+/g, '')
  const padding = '='.repeat((4 - (normalized.length % 4)) % 4)
  const base64 = (normalized + padding).replace(/-/g, '+').replace(/_/g, '/')
  const rawData = window.atob(base64)
  const output = new Uint8Array(new ArrayBuffer(rawData.length))
  for (let i = 0; i < rawData.length; i += 1) output[i] = rawData.charCodeAt(i)
  return output
}

function isIosDevice(): boolean {
  if (typeof navigator === 'undefined') return false
  const userAgent = navigator.userAgent || ''
  if (/iPad|iPhone|iPod/.test(userAgent)) return true
  // iPadOS 13+ 默认使用桌面版 UA；用触控点数补充识别。
  return navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1
}

function isStandalonePwa(): boolean {
  if (typeof navigator === 'undefined') return false
  const nav = navigator as Navigator & { standalone?: boolean }
  if (nav.standalone === true) return true
  try {
    return typeof window.matchMedia === 'function' && window.matchMedia('(display-mode: standalone)').matches
  } catch {
    return false
  }
}

/** 能力检测：安全上下文 + Service Worker + PushManager + Notification；iOS 未安装单独标记。 */
function detectPushSupport(): { supported: boolean; iosInstallRequired: boolean } {
  const secure = typeof window !== 'undefined' && window.isSecureContext === true
  const hasServiceWorker = typeof navigator !== 'undefined' && 'serviceWorker' in navigator && Boolean(navigator.serviceWorker)
  const hasPushManager = typeof window !== 'undefined' && 'PushManager' in window && typeof window.PushManager !== 'undefined'
  const hasNotification = typeof window !== 'undefined' && 'Notification' in window && typeof window.Notification !== 'undefined'
  const iosInstallRequired = isIosDevice() && !isStandalonePwa()
  return {
    supported: secure && hasServiceWorker && hasPushManager && hasNotification && !iosInstallRequired,
    iosInstallRequired,
  }
}

function permissionOf(): NotificationPermission {
  try {
    if (typeof window === 'undefined' || !('Notification' in window) || typeof window.Notification === 'undefined') return 'default'
    return window.Notification.permission
  } catch {
    return 'default'
  }
}

function permissionState(): PushNotificationState {
  const permission = permissionOf()
  if (permission === 'denied') return 'denied'
  if (permission === 'granted') return 'granted_unsubscribed'
  return 'default'
}

function withTimeout<T>(promise: Promise<T>, ms: number, message: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error(message)), ms)
    promise.then(
      (value) => {
        window.clearTimeout(timer)
        resolve(value)
      },
      (reason: unknown) => {
        window.clearTimeout(timer)
        reject(reason instanceof Error ? reason : new Error(message))
      },
    )
  })
}

/** 订阅浏览器推送并设置超时；成功返回 PushSubscription，超时 reject 带可读中文 message 的 Error。 */
function subscribeWithTimeout(
  pushManager: PushManager,
  applicationServerKey: Uint8Array<ArrayBuffer>,
): Promise<PushSubscription> {
  return withTimeout(
    pushManager.subscribe({ userVisibleOnly: true, applicationServerKey }),
    SUBSCRIBE_TIMEOUT_MS,
    SUBSCRIBE_TIMEOUT_MESSAGE,
  )
}

function endpointOf(subscription: PushSubscription): string {
  try {
    const json: unknown = subscription.toJSON()
    if (isRecord(json) && typeof json.endpoint === 'string') return json.endpoint.trim()
  } catch {
    /* 退回到浏览器属性。 */
  }
  return typeof subscription.endpoint === 'string' ? subscription.endpoint.trim() : ''
}

/** 把 PushSubscription 转成后端契约；缺少 endpoint / p256dh / auth 时返回 null（不提交半截数据）。 */
function toPushPayload(subscription: PushSubscription): PushSubscriptionPayload | null {
  let json: unknown
  try {
    json = subscription.toJSON()
  } catch {
    return null
  }
  if (!isRecord(json)) return null
  const endpoint = typeof json.endpoint === 'string' ? json.endpoint.trim() : ''
  const keys = isRecord(json.keys) ? json.keys : null
  const p256dh = keys && typeof keys.p256dh === 'string' ? keys.p256dh.trim() : ''
  const auth = keys && typeof keys.auth === 'string' ? keys.auth.trim() : ''
  if (!endpoint || !p256dh || !auth) return null

  const rawExpiration = json.expirationTime ?? subscription.expirationTime
  let expiresAt: string | null = null
  if (typeof rawExpiration === 'number' && Number.isFinite(rawExpiration) && rawExpiration > 0) {
    const date = new Date(rawExpiration)
    if (!Number.isNaN(date.getTime())) expiresAt = date.toISOString()
  }
  return { endpoint, p256dh, auth, expiresAt }
}

function isInvalidStateError(reason: unknown): boolean {
  // 浏览器抛的是 DOMException；不同实现里它不一定 instanceof Error，所以按 name 判断。
  return typeof reason === 'object' && reason !== null && (reason as { name?: unknown }).name === 'InvalidStateError'
}

/** 把后端的推送错误码翻成可执行的中文提示；未知错误保留真实、可读的 message。 */
function pushErrorMessage(reason: unknown, fallback: string): string {
  if (reason instanceof ApiError) {
    if (reason.code === 'PUSH_ENDPOINT_CONFLICT') return CONFLICT_MESSAGE
    if (reason.code === 'PUSH_SUBSCRIPTION_LIMIT') return LIMIT_MESSAGE
    if (reason.code === 'PUSH_NOT_CONFIGURED') return NOT_CONFIGURED_MESSAGE
    return readableError(reason, fallback)
  }
  return readableError(reason, fallback)
}

export function usePushNotifications(token: string | null): UsePushNotificationsResult {
  const [state, setState] = useState<PushNotificationState>('loading')
  const [enabled, setEnabled] = useState(false)
  const [supported, setSupported] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [hasSubscription, setHasSubscription] = useState(false)

  const generationRef = useRef(0)
  const busyRef = useRef(false)
  const subscriptionRef = useRef<PushSubscription | null>(null)
  const publicKeyRef = useRef<string | null>(null)
  // 本机已退订但 DELETE 失败时记下 endpoint：下次 refresh 先补一次 DELETE，避免留下幽灵订阅。
  const pendingCleanupRef = useRef<string | null>(null)

  const initialize = useCallback(async (): Promise<void> => {
    const activeToken = token
    if (!activeToken) return
    const gen = ++generationRef.current
    const isCurrent = () => generationRef.current === gen

    const support = detectPushSupport()
    setSupported(support.supported)
    setState('loading')
    setError(null)

    try {
      // 上一次“本机已关闭但服务器注销失败”的补退订。
      const pendingEndpoint = pendingCleanupRef.current
      if (pendingEndpoint) {
        try {
          await unsubscribePushRequest(activeToken, pendingEndpoint)
        } catch (reason) {
          if (!isCurrent()) return
          if (isUnauthorizedError(reason)) return
          setEnabled(false)
          setState('error')
          setError(`浏览器提醒的服务器注销还没有成功：${pushErrorMessage(reason, '请稍后重试。')}`)
          return
        }
        if (!isCurrent()) return
        pendingCleanupRef.current = null
      }

      const config = await fetchPushConfigRequest(activeToken)
      if (!isCurrent()) return
      setEnabled(config.enabled)
      if (!config.enabled) {
        publicKeyRef.current = null
        setState('disabled')
        return
      }
      if (!config.publicKey) {
        publicKeyRef.current = null
        setState('error')
        setError('服务器返回的推送配置不完整，当前仅支持站内提醒。')
        return
      }
      publicKeyRef.current = config.publicKey

      if (support.iosInstallRequired) {
        setState('ios_install_required')
        return
      }
      if (!support.supported) {
        setState('unsupported')
        return
      }

      let registration: ServiceWorkerRegistration
      try {
        registration = await withTimeout(navigator.serviceWorker.ready, READY_TIMEOUT_MS, 'Service Worker 还没有就绪，请稍后重试。')
      } catch (reason) {
        if (!isCurrent()) return
        setState('error')
        setError(readableError(reason, 'Service Worker 还没有就绪，请稍后重试。'))
        return
      }
      if (!isCurrent()) return
      const pushManager = registration ? registration.pushManager : undefined
      if (!pushManager) {
        setSupported(false)
        setState('unsupported')
        return
      }

      let subscription: PushSubscription | null
      try {
        subscription = await pushManager.getSubscription()
      } catch (reason) {
        if (!isCurrent()) return
        setState('error')
        setError(pushErrorMessage(reason, '读取本机浏览器提醒订阅没有成功，请稍后重试。'))
        return
      }
      if (!isCurrent()) return

      if (subscription) {
        // 本地已有 subscription：重新 POST 到当前账号，修复服务端丢行/换环境。
        subscriptionRef.current = subscription
        setHasSubscription(true)
        const payload = toPushPayload(subscription)
        if (!payload) {
          setState('error')
          setError('浏览器返回的订阅信息不完整，请关闭后重新开启浏览器提醒。')
          return
        }
        try {
          const result = await subscribePushRequest(activeToken, payload)
          if (!isCurrent()) return
          if (!result.subscribed) {
            setState('error')
            setError('服务器没有确认订阅成功，请稍后重试。')
            return
          }
          setState('subscribed')
          setError(null)
        } catch (reason) {
          if (!isCurrent()) return
          if (isUnauthorizedError(reason)) return
          setState('error')
          setError(pushErrorMessage(reason, '浏览器提醒同步没有成功，请稍后重试。'))
        }
        return
      }

      subscriptionRef.current = null
      setHasSubscription(false)
      setState(permissionState())
    } catch (reason) {
      if (!isCurrent()) return
      if (isUnauthorizedError(reason)) return
      setEnabled(false)
      setState('error')
      setError(pushErrorMessage(reason, '浏览器提醒暂时没有准备好，请稍后重试。'))
    }
  }, [token])

  const refresh = useCallback(async (): Promise<void> => {
    if (!token || busyRef.current) return
    await initialize()
  }, [token, initialize])

  // 登录后初始化；token 变化/卸载时让所有旧异步结果失效；不自动弹权限。
  useEffect(() => {
    if (!token) {
      generationRef.current += 1
      busyRef.current = false
      subscriptionRef.current = null
      publicKeyRef.current = null
      pendingCleanupRef.current = null
      setState('loading')
      setEnabled(false)
      setSupported(false)
      setBusy(false)
      setError(null)
      setHasSubscription(false)
      return
    }
    void initialize()
    return () => {
      generationRef.current += 1
      busyRef.current = false
    }
  }, [token, initialize])

  const subscribe = useCallback(async (): Promise<PushActionResult> => {
    const activeToken = token
    if (!activeToken) return { ok: false, message: '请先登录后再开启浏览器提醒。' }
    if (busyRef.current) return { ok: false, message: '正在处理，请稍候。' }
    if (state !== 'default' && state !== 'granted_unsubscribed') {
      return { ok: false, message: state === 'subscribed' ? '浏览器提醒已经开启。' : '当前状态下不能开启浏览器提醒。' }
    }
    if (typeof window === 'undefined' || typeof window.Notification === 'undefined') {
      return { ok: false, message: '当前浏览器不支持系统通知。' }
    }

    // 关键：Notification.requestPermission() 必须在用户点击的手势里同步发起，
    // 因此这一步之前不能有任何 await。
    const gen = generationRef.current
    let permission: NotificationPermission
    try {
      permission = await window.Notification.requestPermission()
    } catch (reason) {
      const message = readableError(reason, '没有成功请求浏览器通知权限，请稍后重试。')
      if (gen === generationRef.current) {
        setState('error')
        setError(message)
      }
      return { ok: false, message }
    }
    if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }

    if (permission !== 'granted') {
      const denied = permission === 'denied'
      setState(denied ? 'denied' : 'default')
      const message = denied
        ? '浏览器拒绝了通知权限，请到浏览器的网站设置中允许通知后再试。'
        : '还没有获得通知权限，浏览器提醒未开启。'
      setError(message)
      return { ok: false, message }
    }

    busyRef.current = true
    setBusy(true)
    setError(null)

    try {
      let registration: ServiceWorkerRegistration
      try {
        registration = await withTimeout(navigator.serviceWorker.ready, READY_TIMEOUT_MS, 'Service Worker 还没有就绪，请稍后重试。')
      } catch (reason) {
        const message = readableError(reason, 'Service Worker 还没有就绪，请稍后重试。')
        setState('error')
        setError(message)
        return { ok: false, message }
      }
      if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }

      const pushManager = registration ? registration.pushManager : undefined
      if (!pushManager) {
        setSupported(false)
        setState('unsupported')
        return { ok: false, message: '当前浏览器不支持浏览器提醒。' }
      }

      const publicKey = publicKeyRef.current
      if (!publicKey) {
        setState('error')
        setError('服务器没有返回完整的推送配置，请稍后重试。')
        return { ok: false, message: '服务器没有返回完整的推送配置，请稍后重试。' }
      }
      let applicationServerKey: Uint8Array<ArrayBuffer>
      try {
        applicationServerKey = urlBase64ToUint8Array(publicKey)
      } catch {
        setState('error')
        setError('服务器返回的推送公钥格式不正确，请联系管理员。')
        return { ok: false, message: '服务器返回的推送公钥格式不正确，请联系管理员。' }
      }

      let subscription: PushSubscription
      try {
        subscription = await subscribeWithTimeout(pushManager, applicationServerKey)
      } catch (reason) {
        // 浏览器里残留了使用旧 VAPID key 的订阅时会抛 InvalidStateError：清掉旧订阅后重试一次。
        if (!isInvalidStateError(reason)) throw reason
        const stale = await pushManager.getSubscription().catch(() => null)
        if (!stale) throw reason
        await stale.unsubscribe().catch(() => undefined)
        // 重订同样受 SUBSCRIBE_TIMEOUT_MS 约束，避免第二次 subscribe 再次无限挂起。
        subscription = await subscribeWithTimeout(pushManager, applicationServerKey)
      }
      if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }

      subscriptionRef.current = subscription
      setHasSubscription(true)
      const payload = toPushPayload(subscription)
      if (!payload) {
        const message = '浏览器返回的订阅信息不完整，请关闭后重新开启浏览器提醒。'
        setState('error')
        setError(message)
        return { ok: false, message }
      }

      try {
        const result = await subscribePushRequest(activeToken, payload)
        if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }
        if (!result.subscribed) {
          const message = '服务器没有确认订阅成功，请稍后重试。'
          setState('error')
          setError(message)
          return { ok: false, message }
        }
        setState('subscribed')
        setError(null)
        return { ok: true }
      } catch (reason) {
        if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }
        const message = pushErrorMessage(reason, '浏览器提醒订阅没有登记成功，请稍后重试。')
        setState('error')
        setError(message)
        return { ok: false, message }
      }
    } catch (reason) {
      if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }
      const message = pushErrorMessage(reason, '开启浏览器提醒没有成功，请稍后重试。')
      // 还没拿到本机订阅（典型：推送服务连接超时、浏览器拒绝创建订阅）：恢复“未开启/已授权未订阅”
      // 状态并显示可读错误，让“开启浏览器提醒”按钮直接可重试；已经拿到订阅但登记失败时才进入 error
      // （此时 UI 提供“重试同步 / 关闭本机提醒”），不假装成功。
      setState(subscriptionRef.current ? 'error' : permissionState())
      setError(message)
      return { ok: false, message }
    } finally {
      busyRef.current = false
      if (gen === generationRef.current) setBusy(false)
    }
  }, [token, state])

  const unsubscribe = useCallback(async (options?: { silent?: boolean }): Promise<PushActionResult> => {
    const silent = options?.silent === true
    const activeToken = token
    if (!activeToken) return { ok: false, message: '请先登录后再关闭浏览器提醒。' }
    if (busyRef.current) return { ok: false, message: '正在处理，请稍候。' }

    const gen = generationRef.current
    busyRef.current = true
    if (!silent) {
      setBusy(true)
      setError(null)
    }

    try {
      let subscription = subscriptionRef.current
      let lookupError: unknown = null
      if (!subscription) {
        // 本机没有缓存的订阅对象（例如初始化还没拿到）时，再向浏览器要一次。
        try {
          if (typeof navigator !== 'undefined' && navigator.serviceWorker) {
            const registration = await withTimeout(
              navigator.serviceWorker.ready,
              silent ? LOGOUT_READY_TIMEOUT_MS : READY_TIMEOUT_MS,
              'Service Worker 还没有就绪，请稍后重试。',
            )
            const pushManager = registration ? registration.pushManager : undefined
            subscription = pushManager ? await pushManager.getSubscription() : null
          }
        } catch (reason) {
          lookupError = reason
        }
        if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }
      }

      if (!subscription) {
        if (!silent && lookupError) {
          const message = readableError(lookupError, '没有找到本机浏览器提醒订阅，请稍后重试。')
          setState('error')
          setError(message)
          return { ok: false, message }
        }
        if (!silent) {
          subscriptionRef.current = null
          setHasSubscription(false)
          setState(permissionState())
          setError(null)
        }
        return { ok: true }
      }

      const endpoint = endpointOf(subscription)
      // 先关本机，再通知服务器；即使 DELETE 失败，浏览器也不会再收到这个 endpoint 的推送。
      try {
        await subscription.unsubscribe()
      } catch (reason) {
        if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }
        const message = readableError(reason, '关闭本机浏览器提醒没有成功，请稍后重试。')
        if (!silent) {
          setState('error')
          setError(message)
        }
        return { ok: false, message }
      }
      if (gen === generationRef.current) {
        subscriptionRef.current = null
        setHasSubscription(false)
      }

      if (!endpoint) {
        if (!silent) {
          setState(permissionState())
          setError(null)
        }
        return { ok: true }
      }

      try {
        await unsubscribePushRequest(activeToken, endpoint)
        if (gen === generationRef.current) {
          pendingCleanupRef.current = null
          if (!silent) {
            setState(permissionState())
            setError(null)
          }
        }
        return { ok: true }
      } catch (reason) {
        if (gen !== generationRef.current) return { ok: false, message: '登录状态已变化，请重新操作。' }
        pendingCleanupRef.current = endpoint
        const detail = pushErrorMessage(reason, '请稍后重试。')
        const message = `本机浏览器提醒已关闭，但服务器注销没有成功：${detail} 请稍后重试。`
        if (!silent) {
          setState('error')
          setError(message)
        }
        return { ok: false, message }
      }
    } finally {
      busyRef.current = false
      if (gen === generationRef.current) setBusy(false)
    }
  }, [token])

  return {
    state,
    enabled,
    supported,
    busy,
    error,
    hasSubscription,
    subscribe,
    unsubscribe,
    refresh,
  }
}
