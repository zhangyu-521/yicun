import { Buffer } from 'node:buffer'
import { expect, test, type Page } from '@playwright/test'

/**
 * Web Push 前端测试（不访问真实推送服务、不依赖本地后端）。
 * - Notification / navigator.serviceWorker / PushManager / pushManager 全部由 addInitScript 注入；
 * - 鉴权会话直接写入 localStorage，聊天、通知与 push API 全部由 page.route mock；
 * - 断言 UI 状态、真实 API 调用（POST/DELETE body 与 Authorization）以及错误提示。
 */

const AUTH_KEY = 'yicun.auth-session.v1'
const TOKEN = 'e2e-push-token'

// 65 字节未压缩 P-256 公钥（仅用于校验前端把 base64url 正确解码后传给 applicationServerKey）。
const PUBLIC_KEY_BYTES = Uint8Array.from([4, ...Array.from({ length: 64 }, (_, index) => (index * 7 + 3) % 256)])
const PUBLIC_KEY = Buffer.from(PUBLIC_KEY_BYTES).toString('base64url')

const BASE_ENDPOINT = 'https://push.example.test/send/initial-device'
const NEW_ENDPOINT = 'https://push.example.test/send/new-device'
const P256DH = 'mock-p256dh-key'
const AUTH = 'mock-auth-secret'

function makeSession() {
  const now = new Date()
  return {
    token: TOKEN,
    tokenType: 'Bearer',
    expiresAt: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
    user: {
      id: 'push-e2e-user',
      username: 'push_e2e',
      displayName: '提醒验收',
      isActive: true,
      createdAt: now.toISOString(),
      updatedAt: now.toISOString(),
    },
  }
}

interface MockSubscriptionSpec {
  endpoint: string
  p256dh?: string
  auth?: string
  expirationTime?: number | null
}

interface PushMockConfig {
  permission: NotificationPermission
  permissionAfterRequest?: NotificationPermission
  subscription?: MockSubscriptionSpec | null
  newSubscription?: MockSubscriptionSpec
  /** 模拟 Chrome/FCM 不可达：第 N 次（从 1 开始）pushManager.subscribe() 永远不 resolve。 */
  hangSubscribeCall?: number
  /** 模拟旧 VAPID key 残留：第一次 subscribe 抛 InvalidStateError（随后会清旧订阅并重订）。 */
  staleRetryOnFirstSubscribe?: boolean
  /** 配合 staleRetryOnFirstSubscribe：初始化时 getSubscription 先隐藏旧订阅，让页面处于“未订阅”可点击状态。 */
  hideSubscriptionUntilRetry?: boolean
  withoutPushManager?: boolean
  withoutNotification?: boolean
  userAgent?: string
  standalone?: boolean
  authKey: string
  session: unknown
}

interface PushMockSnapshot {
  permission: string
  permissionRequests: number
  userActivationAtRequest: boolean | null
  subscribeCalls: Array<{ userVisibleOnly: boolean; keyBytes: number[] }>
  unsubscribeCalls: number
  getSubscriptionCalls: number
  messageListeners: number
}

/**
 * 必须在浏览器里执行（page.addInitScript）：不能引用外部闭包变量。
 * 注意：这里 mock 了 navigator.serviceWorker，所以 VitePWA 的 registerSW.js 不会真正注册 SW；
 * 页面不会受 Service Worker 缓存影响，page.route 可以稳定拦截所有 API 请求。
 */
function installPushMocks(config: PushMockConfig) {
  const w = window as unknown as {
    __pushMock: PushMockSnapshot
    __pushDispatchMessage: (data: unknown) => void
    PushManager?: unknown
    Notification?: unknown
  }

  let permission: NotificationPermission = config.permission
  const state: PushMockSnapshot = {
    permission,
    permissionRequests: 0,
    userActivationAtRequest: null,
    subscribeCalls: [],
    unsubscribeCalls: 0,
    getSubscriptionCalls: 0,
    messageListeners: 0,
  }
  w.__pushMock = state

  const messageListeners: Array<(event: MessageEvent) => void> = []
  w.__pushDispatchMessage = (data: unknown) => {
    const event = { data } as MessageEvent
    for (const listener of [...messageListeners]) listener(event)
  }

  try {
    localStorage.setItem(config.authKey, JSON.stringify(config.session))
  } catch {
    /* about:blank 等环境没有可用的 localStorage；正式导航时会再次执行。 */
  }

  // ---- Notification ----
  if (config.withoutNotification) {
    Object.defineProperty(w, 'Notification', { configurable: true, writable: true, value: undefined })
  } else {
    const MockNotification = function MockNotification() {
      /* 测试不构造 Notification 实例。 */
    } as unknown as {
      new (...args: unknown[]): unknown
      permission: NotificationPermission
      requestPermission: () => Promise<NotificationPermission>
    }
    Object.defineProperty(MockNotification, 'permission', { configurable: true, get: () => permission })
    MockNotification.requestPermission = async () => {
      state.permissionRequests += 1
      try {
        state.userActivationAtRequest = typeof navigator.userActivation !== 'undefined' ? navigator.userActivation.isActive : null
      } catch {
        state.userActivationAtRequest = null
      }
      permission = config.permissionAfterRequest ?? config.permission
      state.permission = permission
      return permission
    }
    Object.defineProperty(w, 'Notification', { configurable: true, writable: true, value: MockNotification })
  }

  // ---- PushManager ----
  if (config.withoutPushManager) {
    Object.defineProperty(w, 'PushManager', { configurable: true, writable: true, value: undefined })
  } else {
    Object.defineProperty(w, 'PushManager', {
      configurable: true,
      writable: true,
      value: function MockPushManager() {
        /* 只用于通过能力检测。 */
      },
    })
  }

  // ---- pushManager + PushSubscription ----
  type MockSubscription = {
    endpoint: string
    expirationTime: number | null
    options: { userVisibleOnly: boolean; applicationServerKey: null }
    toJSON: () => { endpoint: string; expirationTime: number | null; keys: { p256dh: string; auth: string } }
    unsubscribe: () => Promise<boolean>
  }

  let currentSubscription: MockSubscription | null = null
  const makeSubscription = (spec: MockSubscriptionSpec): MockSubscription => {
    const subscription: MockSubscription = {
      endpoint: spec.endpoint,
      expirationTime: spec.expirationTime ?? null,
      options: { userVisibleOnly: true, applicationServerKey: null },
      toJSON: () => ({
        endpoint: spec.endpoint,
        expirationTime: spec.expirationTime ?? null,
        keys: { p256dh: spec.p256dh ?? '', auth: spec.auth ?? '' },
      }),
      unsubscribe: async () => {
        state.unsubscribeCalls += 1
        if (currentSubscription === subscription) currentSubscription = null
        return true
      },
    }
    return subscription
  }
  if (config.subscription) currentSubscription = makeSubscription(config.subscription)

  const newSpec: MockSubscriptionSpec = config.newSubscription ?? {
    endpoint: NEW_ENDPOINT,
    p256dh: P256DH,
    auth: AUTH,
    expirationTime: null,
  }

  const pushManager = {
    getSubscription: async () => {
      state.getSubscriptionCalls += 1
      // 旧订阅只在第一次 subscribe 触发 InvalidStateError 后才可见（用于驱动 stale 重订分支）。
      if (config.hideSubscriptionUntilRetry && state.subscribeCalls.length === 0) return null
      return currentSubscription
    },
    subscribe: async (options?: { userVisibleOnly?: boolean; applicationServerKey?: ArrayBufferView | ArrayBuffer | string | null }) => {
      const rawKey = options?.applicationServerKey
      let keyBytes: number[] = []
      if (rawKey && typeof rawKey !== 'string') {
        if (ArrayBuffer.isView(rawKey)) {
          keyBytes = Array.from(new Uint8Array(rawKey.buffer, rawKey.byteOffset, rawKey.byteLength))
        } else if (rawKey instanceof ArrayBuffer) {
          keyBytes = Array.from(new Uint8Array(rawKey))
        }
      }
      state.subscribeCalls.push({ userVisibleOnly: options?.userVisibleOnly === true, keyBytes })
      const call = state.subscribeCalls.length
      if (call === 1 && config.staleRetryOnFirstSubscribe) {
        const staleError = new Error('stale subscription uses an old applicationServerKey')
        staleError.name = 'InvalidStateError'
        throw staleError
      }
      if (call === config.hangSubscribeCall) {
        // 永不 settle 的 Promise：模拟 pushManager.subscribe 在 FCM 不可达时无限挂起。
        return new Promise<never>(() => undefined)
      }
      if (!currentSubscription) currentSubscription = makeSubscription(newSpec)
      return currentSubscription
    },
  }

  const registration = {
    scope: `${location.origin}/`,
    pushManager,
    showNotification: async () => undefined,
  }

  const container = {
    controller: null,
    ready: Promise.resolve(registration),
    register: async () => registration,
    getRegistration: async () => registration,
    addEventListener: (type: string, listener: (event: MessageEvent) => void) => {
      if (type !== 'message') return
      messageListeners.push(listener)
      state.messageListeners = messageListeners.length
    },
    removeEventListener: (type: string, listener: (event: MessageEvent) => void) => {
      if (type !== 'message') return
      const index = messageListeners.indexOf(listener)
      if (index >= 0) messageListeners.splice(index, 1)
      state.messageListeners = messageListeners.length
    },
  }
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, get: () => container })

  if (config.userAgent) {
    Object.defineProperty(navigator, 'userAgent', { configurable: true, get: () => config.userAgent })
  }
  if (config.standalone) {
    Object.defineProperty(navigator, 'standalone', { configurable: true, value: true })
  }
}

interface ApiResponse {
  status: number
  body: unknown
}

interface RecordedRequest {
  body: Record<string, unknown>
  authorization: string | null
}

interface PushApiState {
  enabled: boolean
  publicKey: string | null
  postResponses: ApiResponse[]
  deleteResponses: ApiResponse[]
  configRequests: number
  postRequests: RecordedRequest[]
  deleteRequests: RecordedRequest[]
  chatRequests: number
  notificationsRequests: number
  notifications: Array<Record<string, unknown>>
}

type PushApiInit = Partial<Omit<PushApiState, 'postResponses' | 'deleteResponses'>> & {
  postResponses?: ApiResponse[]
  deleteResponses?: ApiResponse[]
}

async function fulfillJson(route: Parameters<Parameters<Page['route']>[1]>[0], status: number, body: unknown) {
  await route.fulfill({
    status,
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(body),
  })
}

const DEFAULT_MOCK: Omit<PushMockConfig, 'authKey' | 'session'> = {
  permission: 'default',
  permissionAfterRequest: 'granted',
  subscription: null,
  newSubscription: { endpoint: NEW_ENDPOINT, p256dh: P256DH, auth: AUTH, expirationTime: null },
}

interface SetupOptions {
  mock?: Partial<Omit<PushMockConfig, 'authKey' | 'session'>>
  api?: PushApiInit
}

/** 安装浏览器 mock + push API 路由，然后打开首页并等待已登录工作区出现。 */
export async function setupPushApp(page: Page, options: SetupOptions = {}): Promise<PushApiState> {
  const api: PushApiState = {
    enabled: true,
    publicKey: PUBLIC_KEY,
    postResponses: [],
    deleteResponses: [],
    configRequests: 0,
    postRequests: [],
    deleteRequests: [],
    chatRequests: 0,
    notificationsRequests: 0,
    notifications: [],
    ...options.api,
  }

  await page.route(/\/api\/v1\/push\/config$/, async (route) => {
    api.configRequests += 1
    await fulfillJson(route, 200, { data: { enabled: api.enabled, publicKey: api.publicKey } })
  })

  await page.route(/\/api\/v1\/push\/subscriptions$/, async (route) => {
    const method = route.request().method()
    const body = (route.request().postDataJSON() ?? {}) as Record<string, unknown>
    const authorization = route.request().headers()['authorization'] ?? null
    if (method === 'POST') {
      api.postRequests.push({ body, authorization })
      const response = api.postResponses.shift() ?? { status: 200, body: { data: { subscribed: true } } }
      await fulfillJson(route, response.status, response.body)
      return
    }
    if (method === 'DELETE') {
      api.deleteRequests.push({ body, authorization })
      const response = api.deleteResponses.shift() ?? { status: 200, body: { data: { unsubscribed: true } } }
      await fulfillJson(route, response.status, response.body)
      return
    }
    await fulfillJson(route, 405, { error: { code: 'METHOD_NOT_ALLOWED', message: '测试未 mock 该请求方法。' } })
  })

  await page.route(/\/api\/v1\/chat\/messages\?/, async (route) => {
    api.chatRequests += 1
    await fulfillJson(route, 200, { data: { messages: [], hasMore: false, nextCursor: null } })
  })

  await page.route(/\/api\/v1\/notifications\?/, async (route) => {
    api.notificationsRequests += 1
    const unread = api.notifications.filter((item) => item.status === 'sent').length
    await fulfillJson(route, 200, { data: { notifications: api.notifications, unreadCount: unread } })
  })

  // 页头回顾入口会在登录后静默读取周报；本 spec 不关心回顾，默认返回空，避免打到真实后端。
  await page.route(/\/api\/v1\/weekly-reviews\/current$/, async (route) => {
    await fulfillJson(route, 200, { data: { review: null } })
  })

  await page.route(/\/api\/v1\/weekly-reviews\?/, async (route) => {
    await fulfillJson(route, 200, { data: { reviews: [] } })
  })

  const mockConfig: PushMockConfig = {
    ...DEFAULT_MOCK,
    ...options.mock,
    authKey: AUTH_KEY,
    session: makeSession(),
  }
  await page.addInitScript(installPushMocks, mockConfig)

  await page.goto('/')
  // 桌面（≥640px）页头有退出按钮；手机（<640px）页头只留菜单按钮（退出在菜单里）。
  if (usesMobileHeader(page)) await expect(page.getByTestId('mobile-menu-trigger')).toBeVisible()
  else await expect(page.getByRole('button', { name: '退出登录' })).toBeVisible()
  return api
}

/** 与 Tailwind `sm` 断点一致：视口宽度 <640px 时页头只显示品牌 + 菜单按钮。 */
function usesMobileHeader(page: Page): boolean {
  return (page.viewportSize()?.width ?? 1280) < 640
}

export async function openSheet(page: Page) {
  if (usesMobileHeader(page)) {
    // 手机：页头没有通知铃铛，先开唯一的菜单按钮，再点「通知」。
    await page.getByTestId('mobile-menu-trigger').click()
    const menu = page.getByTestId('mobile-menu-sheet')
    await expect(menu).toBeVisible()
    await menu.getByTestId('mobile-menu-notifications').click()
    // 菜单动作先关菜单：等它卸载后整页只剩通知这一个 dialog。
    await expect(menu).toHaveCount(0)
  } else {
    await page.getByRole('button', { name: /^通知/ }).click()
  }
  const sheet = page.locator('[role="dialog"]')
  await expect(sheet).toBeVisible()
  return sheet
}

export function pushSection(page: Page) {
  return page.getByTestId('browser-push-section')
}

async function pushSnapshot(page: Page): Promise<PushMockSnapshot> {
  return page.evaluate(() => (window as unknown as { __pushMock: PushMockSnapshot }).__pushMock)
}

async function dispatchServiceWorkerMessage(page: Page, data: unknown) {
  await page.evaluate((payload) => {
    ;(window as unknown as { __pushDispatchMessage: (value: unknown) => void }).__pushDispatchMessage(payload)
  }, data)
}

function notificationItem(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const now = new Date().toISOString()
  return {
    id: 'notif-click-1',
    title: '喝水提醒',
    body: '该喝一杯水啦。',
    payload: {},
    deliverAt: now,
    timezone: 'Asia/Shanghai',
    status: 'sent',
    createdAt: now,
    version: 1,
    ...overrides,
  }
}

test('服务端未启用推送：显示“仅站内提醒（服务器未启用推送）”，不出现可开启按钮也不请求权限', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: { permission: 'default' },
    api: { enabled: false, publicKey: null },
  })
  const sheet = await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'disabled')
  await expect(section).toContainText('当前仅站内提醒（服务器未启用推送）')
  await expect(section.getByTestId('push-status')).toHaveText('仅站内')
  await expect(section.getByTestId('push-enable')).toHaveCount(0)
  await expect(section.getByTestId('push-disable')).toHaveCount(0)
  // 旧的模糊文案已移除，底部说明明确“开启后才会弹出系统通知”。
  await expect(sheet.getByText('是否响铃取决于浏览器的通知权限')).toHaveCount(0)
  await expect(sheet).toContainText('浏览器提醒只在开启后才会弹出系统通知')

  const snapshot = await pushSnapshot(page)
  expect(snapshot.permissionRequests).toBe(0)
  expect(snapshot.subscribeCalls).toEqual([])
  expect(api.configRequests).toBeGreaterThanOrEqual(1)
  expect(api.postRequests).toEqual([])
  expect(api.deleteRequests).toEqual([])
  // 打开面板会触发一次重新检查，但仍然不会自动弹权限。
  await page.waitForTimeout(150)
  expect((await pushSnapshot(page)).permissionRequests).toBe(0)
})

test('默认状态点击开启：手势内请求权限→subscribe(applicationServerKey)→POST→已开启；关闭→本机退订+DELETE', async ({ page }) => {
  const api = await setupPushApp(page, { mock: { permission: 'default', permissionAfterRequest: 'granted' } })
  await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'default')
  await expect(section).toContainText('开启后，提醒到点时会通过系统通知弹出')
  await expect(section.getByTestId('push-status')).toHaveText('未开启')

  // 打开面板（含 push.refresh）不会自动请求权限，也不会有任何订阅请求。
  let snapshot = await pushSnapshot(page)
  expect(snapshot.permissionRequests).toBe(0)
  expect(snapshot.subscribeCalls).toEqual([])
  expect(api.postRequests).toEqual([])

  await section.getByRole('button', { name: '开启浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'subscribed')
  await expect(section.getByTestId('push-status')).toHaveText('已开启')
  await expect(section.getByRole('button', { name: '关闭浏览器提醒' })).toBeVisible()
  await expect(section).toContainText('提醒到点时，会通过系统通知提醒你')

  snapshot = await pushSnapshot(page)
  expect(snapshot.permissionRequests).toBe(1)
  // 权限请求必须在 click 的用户手势内同步发起（不能等任何 await 之后）。
  expect(snapshot.userActivationAtRequest).toBe(true)
  expect(snapshot.subscribeCalls).toHaveLength(1)
  expect(snapshot.subscribeCalls[0].userVisibleOnly).toBe(true)
  expect(snapshot.subscribeCalls[0].keyBytes).toEqual(Array.from(PUBLIC_KEY_BYTES))

  expect(api.postRequests).toHaveLength(1)
  expect(api.postRequests[0].authorization).toBe(`Bearer ${TOKEN}`)
  expect(api.postRequests[0].body).toEqual({
    endpoint: NEW_ENDPOINT,
    p256dh: P256DH,
    auth: AUTH,
    expiresAt: null,
  })

  // 关闭：先本机退订，再 DELETE（只传 endpoint）。
  await section.getByRole('button', { name: '关闭浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')
  await expect(section.getByTestId('push-status')).toHaveText('未开启')
  await expect(section.getByRole('button', { name: '开启浏览器提醒' })).toBeVisible()
  await expect(section).not.toContainText('提醒到点时，会通过系统通知提醒你')

  snapshot = await pushSnapshot(page)
  expect(snapshot.unsubscribeCalls).toBe(1)
  expect(api.deleteRequests).toHaveLength(1)
  expect(api.deleteRequests[0].authorization).toBe(`Bearer ${TOKEN}`)
  expect(api.deleteRequests[0].body).toEqual({ endpoint: NEW_ENDPOINT })
})

test('pushManager.subscribe 永不 resolve：15 秒超时后显示可读错误、释放 busy 并恢复“开启浏览器提醒”可重试', async ({ page }) => {
  // 必须在页面加载前安装 fake clock，页面里创建的 withTimeout 计时器才会被接管。
  await page.clock.install()
  const api = await setupPushApp(page, {
    mock: { permission: 'default', permissionAfterRequest: 'granted', hangSubscribeCall: 1 },
  })
  await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'default')

  await section.getByRole('button', { name: '开启浏览器提醒' }).click()

  // 第一次 subscribe 永不 settle：按钮进入“正在开启…”且禁用，期间不能假装成功。
  const enable = section.getByTestId('push-enable')
  await expect(enable).toHaveText('正在开启…')
  await expect(enable).toBeDisabled()
  await expect(enable).toHaveAttribute('aria-busy', 'true')
  await expect.poll(async () => (await pushSnapshot(page)).subscribeCalls.length).toBe(1)
  await expect(section).toHaveAttribute('data-push-state', 'default')
  expect(api.postRequests).toEqual([])

  // 源码常量 SUBSCRIBE_TIMEOUT_MS=15000；快进 30s（< 60s 通知轮询）即可触发超时。
  await page.clock.fastForward(30_000)

  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')
  await expect(section.getByTestId('push-status')).toHaveText('未开启')
  const error = section.getByTestId('push-error')
  await expect(error).toContainText('浏览器推送服务连接超时，可能是当前网络无法访问浏览器推送服务。')
  await expect(error).toContainText('请重试，或换用 Edge / Safari（iPhone 需添加到主屏幕）')
  // busy 已在 finally 释放：“开启浏览器提醒”按钮恢复可点，不再显示“正在开启…”。
  await expect(enable).toBeVisible()
  await expect(enable).toBeEnabled()
  await expect(enable).toHaveText('开启浏览器提醒')
  await expect(enable).not.toHaveAttribute('aria-busy', 'true')
  // 没拿到订阅：不 POST、状态不是 subscribed（不假成功）。
  expect(api.postRequests).toEqual([])
  let snapshot = await pushSnapshot(page)
  expect(snapshot.permissionRequests).toBe(1)
  expect(snapshot.subscribeCalls).toHaveLength(1)

  // 按钮恢复后可直接重试：第二次 subscribe 正常返回 → 订阅成功并 POST。
  await enable.click()
  await expect(section).toHaveAttribute('data-push-state', 'subscribed')
  await expect(section.getByTestId('push-status')).toHaveText('已开启')
  await expect(section.getByTestId('push-error')).toHaveCount(0)
  await expect(section.getByRole('button', { name: '关闭浏览器提醒' })).toBeEnabled()
  snapshot = await pushSnapshot(page)
  expect(snapshot.permissionRequests).toBe(2)
  expect(snapshot.subscribeCalls).toHaveLength(2)
  expect(api.postRequests).toHaveLength(1)
  expect(api.postRequests[0].body).toEqual({ endpoint: NEW_ENDPOINT, p256dh: P256DH, auth: AUTH, expiresAt: null })
})

test('stale 旧订阅重订同样受超时约束：清掉旧 key 订阅、第二次 subscribe 挂起→超时恢复按钮，重试成功', async ({ page }) => {
  await page.clock.install()
  const api = await setupPushApp(page, {
    mock: {
      permission: 'granted',
      permissionAfterRequest: 'granted',
      subscription: { endpoint: BASE_ENDPOINT, p256dh: 'stale-p256dh', auth: 'stale-auth', expirationTime: null },
      hideSubscriptionUntilRetry: true,
      staleRetryOnFirstSubscribe: true,
      hangSubscribeCall: 2,
    },
  })
  await openSheet(page)
  const section = pushSection(page)
  // 初始化时旧订阅还不可见 → 已授权未订阅，可以点击开启。
  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')

  await section.getByRole('button', { name: '开启浏览器提醒' }).click()
  const enable = section.getByTestId('push-enable')
  // 第一次 subscribe 抛 InvalidStateError → 清掉旧订阅 → 第二次 subscribe 挂起。
  await expect.poll(async () => (await pushSnapshot(page)).subscribeCalls.length).toBe(2)
  await expect(enable).toHaveText('正在开启…')
  await expect(enable).toBeDisabled()
  let snapshot = await pushSnapshot(page)
  expect(snapshot.unsubscribeCalls).toBe(1)
  expect(api.postRequests).toEqual([])

  await page.clock.fastForward(30_000)

  // 重订那次也受 SUBSCRIBE_TIMEOUT_MS 约束：超时后报错并恢复按钮，不留下“正在开启…”。
  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')
  await expect(section.getByTestId('push-error')).toContainText('浏览器推送服务连接超时')
  await expect(enable).toBeEnabled()
  await expect(enable).toHaveText('开启浏览器提醒')
  snapshot = await pushSnapshot(page)
  expect(snapshot.subscribeCalls).toHaveLength(2)
  expect(api.postRequests).toEqual([])

  // 再点一次：第三次 subscribe 正常返回新订阅 → 成功并 POST 新 endpoint。
  await enable.click()
  await expect(section).toHaveAttribute('data-push-state', 'subscribed')
  await expect(section.getByTestId('push-error')).toHaveCount(0)
  snapshot = await pushSnapshot(page)
  expect(snapshot.subscribeCalls).toHaveLength(3)
  expect(api.postRequests).toHaveLength(1)
  expect(api.postRequests[0].body).toEqual({ endpoint: NEW_ENDPOINT, p256dh: P256DH, auth: AUTH, expiresAt: null })
})

test('已授权未订阅（granted_unsubscribed）：显示“未开启”，点击可直接订阅成功', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: { permission: 'granted', permissionAfterRequest: 'granted', subscription: null },
  })
  const section = pushSection(page)
  // 无需打开面板也能初始化；打开面板后检查。
  await openSheet(page)
  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')
  await expect(section).toContainText('浏览器已允许通知，但本机还没有订阅')
  await section.getByRole('button', { name: '开启浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'subscribed')
  expect((await pushSnapshot(page)).permissionRequests).toBe(1)
  expect(api.postRequests).toHaveLength(1)
})

test('denied：说明去浏览器设置恢复，开启按钮不可用，不重复弹权限', async ({ page }) => {
  const api = await setupPushApp(page, { mock: { permission: 'denied', permissionAfterRequest: 'denied' } })
  const sheet = await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'denied')
  await expect(section.getByTestId('push-status')).toHaveText('已被拒绝')
  await expect(section).toContainText('请到浏览器的网站设置中重新允许本站通知')
  const enable = section.getByTestId('push-enable')
  await expect(enable).toBeDisabled()
  await expect(enable).toHaveText('开启浏览器提醒')

  const before = api.configRequests
  await section.getByTestId('push-recheck').click()
  await expect.poll(() => api.configRequests).toBeGreaterThan(before)
  await expect(section).toHaveAttribute('data-push-state', 'denied')
  expect((await pushSnapshot(page)).permissionRequests).toBe(0)
  await expect(sheet.getByText('是否响铃取决于浏览器的通知权限')).toHaveCount(0)
})

test('iOS Safari 未添加到主屏幕：提示“分享→添加到主屏幕，从主屏打开”，不显示开启按钮', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: {
      permission: 'default',
      userAgent:
        'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1',
    },
  })
  const sheet = await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'ios_install_required')
  await expect(section.getByTestId('push-status')).toHaveText('需安装')
  await expect(section).toContainText('iPhone / iPad 需要先安装到主屏幕')
  await expect(section).toContainText('在 Safari 点「分享」→「添加到主屏幕」，再从主屏幕打开一寸')
  await expect(section.getByTestId('push-enable')).toHaveCount(0)
  await expect(sheet.getByRole('button', { name: '开启浏览器提醒' })).toHaveCount(0)
  expect((await pushSnapshot(page)).permissionRequests).toBe(0)
  expect(api.postRequests).toEqual([])
})

test('浏览器不支持推送（缺少 PushManager / Notification）：仅站内提醒，不显示开启按钮', async ({ page }) => {
  await setupPushApp(page, {
    mock: { permission: 'default', withoutPushManager: true, withoutNotification: true },
  })
  const section = pushSection(page)
  await openSheet(page)
  await expect(section).toHaveAttribute('data-push-state', 'unsupported')
  await expect(section.getByTestId('push-status')).toHaveText('不支持')
  await expect(section).toContainText('当前浏览器仅支持站内提醒')
  await expect(section.getByTestId('push-enable')).toHaveCount(0)
  await expect(section.getByTestId('push-disable')).toHaveCount(0)
  expect((await pushSnapshot(page)).permissionRequests).toBe(0)
})

test('登录后已有本地 subscription：自动重新 POST 同步；退出登录先本机退订并 DELETE endpoint', async ({ page }) => {
  const expiresAtMs = Date.parse('2030-01-02T03:04:05.000Z')
  const api = await setupPushApp(page, {
    mock: {
      permission: 'granted',
      permissionAfterRequest: 'granted',
      subscription: {
        endpoint: BASE_ENDPOINT,
        p256dh: 'initial-p256dh',
        auth: 'initial-auth',
        expirationTime: expiresAtMs,
      },
    },
  })

  // 不打开通知面板也会在登录后自动同步本地已有的 subscription。
  await expect.poll(() => api.postRequests.length).toBe(1)
  expect(api.postRequests[0].authorization).toBe(`Bearer ${TOKEN}`)
  expect(api.postRequests[0].body).toEqual({
    endpoint: BASE_ENDPOINT,
    p256dh: 'initial-p256dh',
    auth: 'initial-auth',
    expiresAt: '2030-01-02T03:04:05.000Z',
  })
  let snapshot = await pushSnapshot(page)
  expect(snapshot.permissionRequests).toBe(0)
  expect(snapshot.subscribeCalls).toEqual([])

  // 打开面板确认状态为已开启。
  await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'subscribed')
  // 打开面板会刷新并重新同步；这是幂等的 POST。
  await expect.poll(() => api.postRequests.length).toBeGreaterThanOrEqual(2)

  // 退出登录：在清 token 前 best-effort 退订（本机 + DELETE），随后才清会话。
  await page.getByRole('button', { name: '关闭通知' }).click()
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page.getByText('把今天的事，说给一寸听。')).toBeVisible({ timeout: 10_000 })

  snapshot = await pushSnapshot(page)
  expect(snapshot.unsubscribeCalls).toBe(1)
  expect(api.deleteRequests).toHaveLength(1)
  expect(api.deleteRequests[0].authorization).toBe(`Bearer ${TOKEN}`)
  expect(api.deleteRequests[0].body).toEqual({ endpoint: BASE_ENDPOINT })
  expect(api.postRequests.length).toBeGreaterThanOrEqual(2)
  const session = await page.evaluate((key) => localStorage.getItem(key), AUTH_KEY)
  expect(session).toBeNull()
  // 退出后不会再有同步 POST。
  const postsAfterLogout = api.postRequests.length
  await page.waitForTimeout(200)
  expect(api.postRequests.length).toBe(postsAfterLogout)
})

test('同 endpoint 换账号：同步 POST 返回 409 PUSH_ENDPOINT_CONFLICT 时显示冲突提示，可关闭本机提醒', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: {
      permission: 'granted',
      permissionAfterRequest: 'granted',
      subscription: { endpoint: BASE_ENDPOINT, p256dh: 'initial-p256dh', auth: 'initial-auth', expirationTime: null },
    },
    api: {
      // 登录后自动 re-sync 的 POST → 409 conflict；打开面板会再刷新同步一次，同样返回冲突。
      postResponses: [
        {
          status: 409,
          body: { error: { code: 'PUSH_ENDPOINT_CONFLICT', message: 'push endpoint belongs to another user' } },
        },
        {
          status: 409,
          body: { error: { code: 'PUSH_ENDPOINT_CONFLICT', message: 'push endpoint belongs to another user' } },
        },
      ],
    },
  })
  await openSheet(page)
  const section = pushSection(page)
  await expect(section).toHaveAttribute('data-push-state', 'error')
  await expect(section.getByTestId('push-status')).toHaveText('出了点问题')
  await expect(section.getByTestId('push-error')).toContainText('该浏览器已绑定其他账号，请先用原账号关闭浏览器提醒')
  await expect(section.getByTestId('push-error')).toContainText('清除本站数据')
  // 后端原始 message 不应该被当成唯一提示覆盖掉可执行文案；成功状态也不能被假装出来。
  await expect(section).not.toContainText('提醒到点时，会通过系统通知提醒你')

  // 冲突时仍可“关闭本机提醒”来自救：本机退订 + DELETE 仅传 endpoint（后端幂等，返回 unsubscribed=false）。
  await section.getByTestId('push-close-local').click()
  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')
  await expect(section.getByRole('button', { name: '开启浏览器提醒' })).toBeVisible()
  expect((await pushSnapshot(page)).unsubscribeCalls).toBe(1)
  expect(api.deleteRequests).toHaveLength(1)
  expect(api.deleteRequests[0].body).toEqual({ endpoint: BASE_ENDPOINT })
})

test('409 PUSH_SUBSCRIPTION_LIMIT：设备数超限时显示可读提示，不假装已开启', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: { permission: 'default', permissionAfterRequest: 'granted' },
    api: {
      postResponses: [
        {
          status: 409,
          body: { error: { code: 'PUSH_SUBSCRIPTION_LIMIT', message: 'push subscription limit reached' } },
        },
      ],
    },
  })
  const section = pushSection(page)
  await openSheet(page)
  await expect(section).toHaveAttribute('data-push-state', 'default')
  await section.getByRole('button', { name: '开启浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'error')
  await expect(section.getByTestId('push-error')).toContainText('浏览器提醒设备数已达上限')
  await expect(section.getByTestId('push-error')).toContainText('请先在本账号其他设备关闭提醒')
  await expect(section.getByTestId('push-status')).toHaveText('出了点问题')
  await expect(section).not.toContainText('提醒到点时，会通过系统通知提醒你')
  // POST 失败后本机 subscription 已存在：可重试同步，也可关闭本机提醒。
  await expect(section.getByTestId('push-retry')).toBeVisible()
  await expect(section.getByTestId('push-close-local')).toBeVisible()
  expect(api.postRequests).toHaveLength(1)
})

test('503 PUSH_NOT_CONFIGURED：后端未配置推送时显示可读错误，不假装已开启', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: { permission: 'default', permissionAfterRequest: 'granted' },
    api: {
      postResponses: [
        {
          status: 503,
          body: { error: { code: 'PUSH_NOT_CONFIGURED', message: 'web push is not configured' } },
        },
      ],
    },
  })
  const section = pushSection(page)
  await openSheet(page)
  await section.getByRole('button', { name: '开启浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'error')
  await expect(section.getByTestId('push-error')).toContainText('服务器尚未启用浏览器推送，当前仅支持站内提醒')
  await expect(section.getByTestId('push-status')).toHaveText('出了点问题')
  await expect(section).not.toContainText('提醒到点时，会通过系统通知提醒你')
  expect(api.postRequests).toHaveLength(1)
})

test('DELETE 失败：本机已关闭但明确报错；重试时补发 DELETE 并回到未开启状态', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: {
      permission: 'granted',
      permissionAfterRequest: 'granted',
      subscription: { endpoint: BASE_ENDPOINT, p256dh: 'initial-p256dh', auth: 'initial-auth', expirationTime: null },
    },
    api: {
      deleteResponses: [
        { status: 500, body: { error: { code: 'INTERNAL_ERROR', message: '服务器开小差了，请稍后重试。' } } },
        { status: 200, body: { data: { unsubscribed: true } } },
      ],
    },
  })
  const section = pushSection(page)
  await openSheet(page)
  await expect(section).toHaveAttribute('data-push-state', 'subscribed')
  await section.getByRole('button', { name: '关闭浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'error')
  await expect(section.getByTestId('push-error')).toContainText('本机浏览器提醒已关闭，但服务器注销没有成功')
  await expect(section.getByTestId('push-error')).toContainText('服务器开小差了，请稍后重试。')
  expect((await pushSnapshot(page)).unsubscribeCalls).toBe(1)
  expect(api.deleteRequests).toHaveLength(1)
  // 本机订阅已经移除，但服务器侧待清理：此时只提供“重试”，不会假装已完全关闭。
  await expect(section.getByTestId('push-close-local')).toHaveCount(0)

  await section.getByTestId('push-retry').click()
  await expect(section).toHaveAttribute('data-push-state', 'granted_unsubscribed')
  await expect(section.getByRole('button', { name: '开启浏览器提醒' })).toBeVisible()
  await expect.poll(() => api.deleteRequests.length).toBe(2)
  expect(api.deleteRequests[1].body).toEqual({ endpoint: BASE_ENDPOINT })
  // 打开面板时有一次刷新同步（连同登录后的自动同步共 2 次 POST）；补发 DELETE 成功后不再重新 POST。
  expect(api.postRequests).toHaveLength(2)
})

test('Service Worker 通知点击消息：打开通知抽屉并刷新通知列表', async ({ page }) => {
  const api = await setupPushApp(page, {
    mock: { permission: 'granted', subscription: null },
    api: { notifications: [notificationItem()] },
  })
  await expect(page.getByRole('button', { name: /^通知，1 条未读/ })).toBeVisible()
  // 等 ChatApp 注册好 message 监听。
  await expect.poll(async () => (await pushSnapshot(page)).messageListeners).toBeGreaterThanOrEqual(1)
  const before = api.notificationsRequests
  await dispatchServiceWorkerMessage(page, { type: 'yicun:notification-click', notificationId: 'notif-click-1' })
  const sheet = page.locator('[role="dialog"]')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByText('喝水提醒')).toBeVisible()
  await expect.poll(() => api.notificationsRequests).toBeGreaterThan(before)
  // 无关消息不会打开面板或触发刷新。
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()
  const afterClose = api.notificationsRequests
  await dispatchServiceWorkerMessage(page, { type: 'some-other-message' })
  await page.waitForTimeout(150)
  await expect(sheet).toBeHidden()
  expect(api.notificationsRequests).toBe(afterClose)
})

test('390px 手机宽度：浏览器提醒栏（含超长错误）不横向溢出，按钮可点', async ({ browser }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  const longMessage = `订阅失败：${'x'.repeat(180)}`
  const api = await setupPushApp(page, {
    mock: { permission: 'default', permissionAfterRequest: 'granted' },
    api: {
      postResponses: [{ status: 409, body: { error: { code: 'PUSH_BAD_URL', message: longMessage } } }],
    },
  })
  const section = pushSection(page)
  await openSheet(page)
  await section.getByRole('button', { name: '开启浏览器提醒' }).click()
  await expect(section).toHaveAttribute('data-push-state', 'error')
  // 未知错误码保留后端真实 message，且超长无空格文本必须换行。
  await expect(section.getByTestId('push-error')).toContainText('订阅失败：')
  await expect(section.getByTestId('push-error')).toContainText('x'.repeat(100))

  const layout = await section.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    const dialog = element.closest('[role="dialog"]')
    const dialogRect = dialog ? dialog.getBoundingClientRect() : null
    const buttons = Array.from(element.querySelectorAll('button')).map((button) => {
      const r = button.getBoundingClientRect()
      return { left: r.left, right: r.right }
    })
    return {
      left: rect.left,
      right: rect.right,
      scrollWidth: element.scrollWidth,
      clientWidth: element.clientWidth,
      dialog: dialogRect ? { left: dialogRect.left, right: dialogRect.right } : null,
      buttons,
    }
  })
  expect(layout.left).toBeGreaterThanOrEqual(0)
  expect(layout.right).toBeLessThanOrEqual(391)
  expect(layout.scrollWidth - layout.clientWidth).toBeLessThanOrEqual(1)
  expect(layout.dialog).not.toBeNull()
  if (layout.dialog) {
    expect(layout.dialog.left).toBeGreaterThanOrEqual(0)
    expect(layout.dialog.right).toBeLessThanOrEqual(391)
  }
  for (const button of layout.buttons) {
    expect(button.left).toBeGreaterThanOrEqual(0)
    expect(button.right).toBeLessThanOrEqual(391)
  }
  const documentOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(documentOverflow).toBeLessThanOrEqual(1)
  // 错误态按钮仍可操作。
  await expect(section.getByTestId('push-retry')).toBeEnabled()
  await expect(section.getByTestId('push-close-local')).toBeEnabled()
  expect(api.postRequests).toHaveLength(1)
  await context.close()
})
