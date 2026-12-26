import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test'
import path from 'node:path'
import type { WeeklyReview, WeeklyReviewCommentary } from '../src/types'

/**
 * 周末回顾前端验收（不依赖真实后端）：
 * - localStorage 注入登录会话；聊天、通知、推送配置、回顾接口全部由 page.route mock；
 * - 覆盖设计文档第 8 节前端 1–7 条，并补充：空周 + 往期、标记已读失败重试、加载骨架、
 *   跨周轮询、键盘 / 可访问名称 / 七日足迹 aria、390px 长昵称 / 长文案 / 大金额无横向溢出。
 */

const AUTH_KEY = 'yicun.auth-session.v1'
const TOKEN = 'e2e-weekly-token'
const SEEN_AT = '2026-12-24T02:00:00.000Z'
const ERROR_MESSAGE = '服务器开小差了，请稍后重试。'
const COMMENTARY_CREATED_AT = '2026-12-24T02:10:00.000Z'
const SHOTS_DIR = path.resolve(process.cwd(), '..', 'docs', 'screenshots')

// 各周固定点评 fixture：中文纯文本（无英文 / 解释小字），历史周互不相同以便断言「不串点评」。
const COMMENTARY_TEXTS: Record<string, string> = {
  '2026-12-14': '这一周你记下了自己的节奏，花销与锻炼都留在了纸页上。新的一周，按自己的步调慢慢走。',
  '2026-12-07': '这一周你走了不少路，也给自己留了歇脚的时间。愿下一周同样安稳。',
  '2026-11-30': '这一周你写下了工作里的点滴，也没有忘记照顾生活。下一周继续轻轻向前。',
  '2026-12-21': '这一周你翻开新的一页，记下了想记住的片刻。愿下一周依然从容。',
}
const DEFAULT_COMMENTARY_TEXT = '这一周你认真生活，也记下了属于自己的片刻。愿下一周从容。'
// 含换行与尖括号：验证 fallback 文本正常展示、按纯文本渲染（不解析标记）、保留换行。
const FALLBACK_COMMENTARY_TEXT = '这一周你记下了 11 条记录，也照顾了自己的生活。\n<b>下一周，按自己的步调继续。</b>'

// 生产构建会注册 PWA Service Worker；若它接管页面，后续 fetch 不再经过 page.route，
// 会落到 Vite 代理并 ECONNREFUSED。本 spec 全部走 mock，因此阻止 SW 注册。
test.use({ serviceWorkers: 'block' })

function makeSession(displayName: string) {
  const now = new Date()
  return {
    token: TOKEN,
    tokenType: 'Bearer',
    expiresAt: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
    user: {
      id: 'weekly-e2e-user',
      username: 'weekly_e2e',
      displayName,
      isActive: true,
      createdAt: now.toISOString(),
      updatedAt: now.toISOString(),
    },
  }
}

function addDays(date: string, days: number): string {
  const [year, month, day] = date.split('-').map(Number)
  const value = new Date(Date.UTC(year, month - 1, day + days))
  return `${value.getUTCFullYear()}-${String(value.getUTCMonth() + 1).padStart(2, '0')}-${String(value.getUTCDate()).padStart(2, '0')}`
}

function makeDaily(weekStart: string, records: number[], expenses: string[]): WeeklyReview['daily'] {
  return records.map((count, index) => ({
    date: addDays(weekStart, index),
    records: count,
    expenseTotal: expenses[index] ?? '0.00',
  }))
}

/** 当前周：12.14 – 12.20（未读）。数值与 daily 对齐：支出 356.00（8 笔），锻炼 3 次 128 分钟。 */
function currentReview(overrides: Partial<WeeklyReview> = {}): WeeklyReview {
  return {
    weekStart: '2026-12-14',
    weekEnd: '2026-12-20',
    timezone: 'Asia/Shanghai',
    summary: '这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。',
    expense: { total: '356.00', currency: 'CNY', count: 8, previous: { total: '320.00', count: 6 } },
    exercise: { count: 3, minutes: '128', previous: { count: 2, minutes: '100' } },
    sleep: { nights: 6, averageHours: '7.2', previous: { nights: 5, averageHours: '6.8' } },
    workLog: { entries: 2, tasks: 7 },
    otherKinds: [{ kind: 'reading', name: '阅读', count: 2 }],
    daily: makeDaily(
      '2026-12-14',
      [2, 1, 3, 0, 2, 1, 2],
      ['35.00', '0.00', '120.00', '0.00', '56.00', '45.00', '100.00'],
    ),
    seenAt: null,
    ...overrides,
  }
}

/** 上一周：12.07 – 12.13。没有睡眠 / 工作日志 / 其它，也没有更早一周的环比。 */
function previousReview(): WeeklyReview {
  return {
    weekStart: '2026-12-07',
    weekEnd: '2026-12-13',
    timezone: 'Asia/Shanghai',
    summary: '这一周你花了 ¥320.00，锻炼了 2 次、共 100 分钟。',
    expense: { total: '320.00', currency: 'CNY', count: 6, previous: null },
    exercise: { count: 2, minutes: '100', previous: null },
    sleep: null,
    workLog: null,
    otherKinds: [],
    daily: makeDaily(
      '2026-12-07',
      [1, 2, 1, 1, 0, 1, 0],
      ['50.00', '60.00', '40.00', '70.00', '0.00', '100.00', '0.00'],
    ),
    // 历史周 seenAt 可以是 null（没点开过），但前端不得据此显示未读。
    seenAt: null,
  }
}

/** 更早一周：11.30 – 12.06。只有支出 + 工作日志；锻炼为 0。 */
function olderReview(): WeeklyReview {
  return {
    weekStart: '2026-11-30',
    weekEnd: '2026-12-06',
    timezone: 'Asia/Shanghai',
    summary: '这一周你花了 ¥88.00，写下 1 条工作日志。',
    expense: { total: '88.00', currency: 'CNY', count: 2, previous: null },
    exercise: { count: 0, minutes: '0', previous: null },
    sleep: null,
    workLog: { entries: 1, tasks: 3 },
    otherKinds: [],
    daily: makeDaily(
      '2026-11-30',
      [1, 0, 0, 1, 1, 0, 0],
      ['30.00', '0.00', '0.00', '58.00', '0.00', '0.00', '0.00'],
    ),
    seenAt: null,
  }
}

/** 跨周后的新一周：12.21 – 12.27（尚未查看）。 */
function nextReview(): WeeklyReview {
  return {
    weekStart: '2026-12-21',
    weekEnd: '2026-12-27',
    timezone: 'Asia/Shanghai',
    summary: '这一周你花了 ¥102.50，读了 2 次书。',
    expense: { total: '102.50', currency: 'CNY', count: 3, previous: { total: '356.00', count: 8 } },
    exercise: { count: 1, minutes: '45.5', previous: { count: 3, minutes: '128' } },
    sleep: null,
    workLog: null,
    otherKinds: [{ kind: 'reading', name: '阅读', count: 2 }],
    daily: makeDaily(
      '2026-12-21',
      [2, 0, 1, 1, 0, 1, 0],
      ['40.00', '0.00', '20.00', '42.50', '0.00', '0.00', '0.00'],
    ),
    seenAt: null,
  }
}

/** 站内通知样例：默认一条未读的「喝水提醒」，可按需覆盖状态 / 标题。 */
function notificationItem(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const now = new Date().toISOString()
  return {
    id: 'notif-mobile-1',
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

interface SeenResponse {
  status?: number
  body?: unknown
  seenAt?: string
}

interface WeeklyApiState {
  current: WeeklyReview | null
  reviews: WeeklyReview[]
  failCurrent: boolean
  failHistory: boolean
  currentRequests: number
  historyRequests: number
  chatRequests: number
  notificationsRequests: number
  pushConfigRequests: number
  notifications: Array<Record<string, unknown>>
  /** 覆盖通知接口返回的未读数；null 表示按 status === 'sent' 计数。 */
  notificationUnreadCount: number | null
  seenRequests: Array<{ weekStart: string; method: string; authorization: string | null }>
  seenResponses: SeenResponse[]
  /** 点评 POST 记录（含成功的与失败的；按请求顺序）。 */
  commentaryRequests: Array<{ weekStart: string; method: string; authorization: string | null }>
  /** 剩余应返回 500 的点评 POST 次数（可在用例中途调整）。 */
  commentaryFailuresRemaining: number
  currentGate: Promise<void> | null
  /** 跨周测试用：切换服务端返回的 current / reviews。 */
  currentReview: WeeklyReview | null
  historyReviews: WeeklyReview[]
}

interface SetupOptions {
  current?: WeeklyReview | null
  reviews?: WeeklyReview[]
  displayName?: string
  failCurrent?: boolean
  failHistory?: boolean
  /** current 接口返回 401，用来验证回顾静默请求不会触发全局登出。 */
  currentUnauthorized?: boolean
  seenResponses?: SeenResponse[]
  /** 让 current 请求挂起，用来断言加载骨架。 */
  holdCurrent?: Promise<void>
  /** 通知列表与未读数（移动端菜单的通知徽标 / 通知面板用例使用）。 */
  notifications?: Array<Record<string, unknown>>
  notificationUnreadCount?: number
  /** 前 N 次点评 POST 返回 500（验证失败态 + 重试；默认 0 次失败）。 */
  commentaryFailures?: number
  /** 按周覆盖点评正文；未列出的周使用内置中文 fixture。 */
  commentaryTexts?: Record<string, string>
  /** 点评来源，默认 llm；可设为 fallback 验证兜底文本同样正常展示。 */
  commentarySource?: string
  /** 指定周的点评 POST 挂起（验证加载态 / 切换周次时旧响应晚到不串点评）。 */
  commentaryHolds?: Record<string, Promise<void>>
  /** 设为 false 时点评成功也不写回 GET 响应（模拟 fallback 不落库；默认写回）。 */
  persistCommentary?: boolean
}

async function fulfillJson(
  route: Parameters<Parameters<Page['route']>[1]>[0],
  status: number,
  body: unknown,
) {
  await route.fulfill({
    status,
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(body),
  })
}

async function setupWeeklyApp(page: Page, options: SetupOptions = {}): Promise<WeeklyApiState> {
  const api: WeeklyApiState = {
    current: options.current === undefined ? currentReview() : options.current,
    reviews: options.reviews ?? [],
    failCurrent: options.failCurrent === true,
    failHistory: options.failHistory === true,
    currentRequests: 0,
    historyRequests: 0,
    chatRequests: 0,
    notificationsRequests: 0,
    pushConfigRequests: 0,
    notifications: options.notifications ?? [],
    notificationUnreadCount: options.notificationUnreadCount ?? null,
    seenRequests: [],
    seenResponses: [...(options.seenResponses ?? [])],
    commentaryRequests: [],
    commentaryFailuresRemaining: options.commentaryFailures ?? 0,
    currentGate: options.holdCurrent ?? null,
    currentReview: options.current === undefined ? currentReview() : options.current,
    historyReviews: options.reviews ?? [],
  }
  const commentaryTexts = options.commentaryTexts ?? {}
  const commentaryHolds = options.commentaryHolds ?? {}
  const commentarySource = options.commentarySource ?? 'llm'
  const persistCommentary = options.persistCommentary !== false
  const commentaryFor = (weekStart: string): WeeklyReviewCommentary => ({
    text: commentaryTexts[weekStart] ?? COMMENTARY_TEXTS[weekStart] ?? DEFAULT_COMMENTARY_TEXT,
    source: commentarySource,
    model: commentarySource === 'llm' ? 'mock-llm' : null,
    createdAt: COMMENTARY_CREATED_AT,
  })

  await page.addInitScript(
    ({ authKey, session }) => {
      try {
        localStorage.setItem(authKey, JSON.stringify(session))
      } catch {
        /* about:blank 等环境没有 localStorage；正式导航时会再次执行。 */
      }
    },
    { authKey: AUTH_KEY, session: makeSession(options.displayName ?? '周记验收') },
  )

  await page.route(/\/api\/v1\/chat\/messages\?/, async (route) => {
    api.chatRequests += 1
    await fulfillJson(route, 200, { data: { messages: [], hasMore: false, nextCursor: null } })
  })

  await page.route(/\/api\/v1\/notifications\?/, async (route) => {
    api.notificationsRequests += 1
    const unread = api.notificationUnreadCount
      ?? api.notifications.filter((item) => item.status === 'sent').length
    await fulfillJson(route, 200, { data: { notifications: api.notifications, unreadCount: unread } })
  })

  await page.route(/\/api\/v1\/push\/config$/, async (route) => {
    api.pushConfigRequests += 1
    await fulfillJson(route, 200, { data: { enabled: false, publicKey: null } })
  })

  await page.route(/\/api\/v1\/push\/subscriptions$/, async (route) => {
    await fulfillJson(route, 200, { data: { subscribed: false, unsubscribed: true } })
  })

  await page.route(/\/api\/v1\/weekly-reviews\/current$/, async (route) => {
    api.currentRequests += 1
    // 先拍下响应快照再等待 gate：这样「在途 GET 晚于 POST seen 返回」测试能真实返回旧 seenAt=null。
    const snapshot = api.current
    if (api.currentGate) await api.currentGate
    if (options.currentUnauthorized) {
      await fulfillJson(route, 401, {
        error: { code: 'UNAUTHORIZED', message: '未登录或 Token 无效', fields: {} },
      })
      return
    }
    if (api.failCurrent) {
      await fulfillJson(route, 500, { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } })
      return
    }
    await fulfillJson(route, 200, { data: { review: snapshot } })
  })

  await page.route(/\/api\/v1\/weekly-reviews\?/, async (route) => {
    api.historyRequests += 1
    if (api.failHistory) {
      await fulfillJson(route, 500, { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } })
      return
    }
    await fulfillJson(route, 200, { data: { reviews: api.reviews } })
  })

  await page.route(/\/api\/v1\/weekly-reviews\/[^/]+\/seen$/, async (route) => {
    const request = route.request()
    const match = /\/weekly-reviews\/([^/]+)\/seen$/.exec(new URL(request.url()).pathname)
    const weekStart = match ? decodeURIComponent(match[1]) : ''
    api.seenRequests.push({
      weekStart,
      method: request.method(),
      authorization: request.headers()['authorization'] ?? null,
    })
    const next = api.seenResponses.shift()
    if (next && (next.status ?? 200) >= 400) {
      await fulfillJson(
        route,
        next.status ?? 500,
        next.body ?? { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } },
      )
      return
    }
    const seenAt = next?.seenAt ?? SEEN_AT
    const apply = (review: WeeklyReview): WeeklyReview =>
      review.weekStart === weekStart ? { ...review, seenAt } : review
    api.current = api.current ? apply(api.current) : api.current
    api.currentReview = api.currentReview ? apply(api.currentReview) : api.currentReview
    api.reviews = api.reviews.map(apply)
    api.historyReviews = api.historyReviews.map(apply)
    const updated =
      api.reviews.find((item) => item.weekStart === weekStart)
      ?? (api.current && api.current.weekStart === weekStart ? api.current : null)
    if (!updated) {
      await fulfillJson(route, 404, {
        error: { code: 'WEEKLY_REVIEW_NOT_FOUND', message: '没有找到这一周的回顾。' },
      })
      return
    }
    await fulfillJson(route, 200, { data: { review: updated } })
  })

  // 周报点评：默认按周成功返回固定中文 fixture，并把点评写回 review 模拟后端缓存；
  // 用例可控制失败次数 / 挂起 / 来源，断言自动请求、失败重试、历史周不串与已有点评不重复请求。
  await page.route(/\/api\/v1\/weekly-reviews\/[^/]+\/commentary$/, async (route) => {
    const request = route.request()
    const match = /\/weekly-reviews\/([^/]+)\/commentary$/.exec(new URL(request.url()).pathname)
    const weekStart = match ? decodeURIComponent(match[1]) : ''
    api.commentaryRequests.push({
      weekStart,
      method: request.method(),
      authorization: request.headers()['authorization'] ?? null,
    })
    const hold = commentaryHolds[weekStart]
    if (hold) await hold
    if (api.commentaryFailuresRemaining > 0) {
      api.commentaryFailuresRemaining -= 1
      await fulfillJson(route, 500, { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } })
      return
    }
    const commentary = commentaryFor(weekStart)
    if (persistCommentary) {
      const apply = (review: WeeklyReview): WeeklyReview =>
        review.weekStart === weekStart ? { ...review, commentary } : review
      api.current = api.current ? apply(api.current) : api.current
      api.currentReview = api.currentReview ? apply(api.currentReview) : api.currentReview
      api.reviews = api.reviews.map(apply)
      api.historyReviews = api.historyReviews.map(apply)
    }
    await fulfillJson(route, 200, { data: { commentary } })
  })

  await page.goto('/')
  // 桌面（≥640px）等桌面「回顾」入口；手机（<640px）该入口隐藏，等页头唯一的菜单按钮。
  if (usesMobileHeader(page)) await expect(page.getByTestId('mobile-menu-trigger')).toBeVisible()
  else await expect(page.getByTestId('weekly-review-trigger')).toBeVisible()
  return api
}

/** 与 Tailwind `sm` 断点一致：视口宽度 <640px 时页头只显示品牌 + 菜单按钮。 */
function usesMobileHeader(page: Page): boolean {
  return (page.viewportSize()?.width ?? 1280) < 640
}

/** 390×844 手机上下文（isMobile / hasTouch / zh-CN），与既有 390px 用例保持一致。 */
async function newMobileSession(browser: Browser): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  return { context, page }
}

async function openMobileMenu(page: Page) {
  await page.getByTestId('mobile-menu-trigger').click()
  const menu = page.getByTestId('mobile-menu-sheet')
  await expect(menu).toBeVisible()
  return menu
}

test('1. 未读当前回顾：首屏 Banner 展示日期、摘要与关键数字，且整卡是单一可交互元素', async ({ page }) => {
  await setupWeeklyApp(page, { current: currentReview(), reviews: [currentReview(), previousReview(), olderReview()] })

  const banner = page.getByTestId('weekly-review-banner')
  await expect(banner).toBeVisible()
  await expect(banner).toHaveAttribute('aria-haspopup', 'dialog')
  await expect(banner).toContainText('上周回顾')
  await expect(banner).toContainText('12.14 – 12.20')
  await expect(banner).toContainText('这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。')
  await expect(banner).toContainText('¥356.00')
  await expect(banner).toContainText('3 次 · 128 分钟')
  await expect(banner).toContainText('7.2 小时')

  // 文案清理：英文 eyebrow、周序号/年份小字、文字 CTA 都不再出现。
  await expect(banner).not.toContainText('Weekly Review')
  await expect(banner).not.toContainText('2026')
  await expect(banner).not.toContainText('W51')
  await expect(banner).not.toContainText('翻开回顾')
  await expect(banner).not.toContainText('→')
  // CTA 只剩一枚 aria-hidden 的圆形箭头图标（无可见文字）。
  const cta = banner.getByTestId('weekly-review-cta')
  await expect(cta).toHaveAttribute('aria-hidden', 'true')
  await expect(cta).toHaveText('')
  await expect(cta.locator('svg')).toHaveCount(1)
  // 完整描述仍保留在整卡唯一的 aria-label 上。
  await expect(banner).toHaveAttribute(
    'aria-label',
    '12.14 – 12.20 的上周回顾：这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。 支出 ¥356.00，锻炼 3 次、128 分钟，平均睡眠 7.2 小时。翻开查看。',
  )

  // 整卡是单一 <button>：内部不得再嵌 button / a。
  await expect(banner.locator('button, a')).toHaveCount(0)

  const trigger = page.getByTestId('weekly-review-trigger')
  // 桌面 1440：原有快捷入口保持不变；移动端菜单按钮不出现。
  await expect(trigger).toBeVisible()
  await expect(page.getByRole('button', { name: /^通知，没有未读$/ })).toBeVisible()
  await expect(page.getByRole('button', { name: '退出登录' })).toBeVisible()
  await expect(page.getByTestId('mobile-menu-trigger')).toBeHidden()
  await expect(trigger).toHaveAttribute('data-unread', 'true')
  await expect(trigger).toHaveAttribute('aria-label', '回顾，有未读的上周回顾')
  await expect(page.getByTestId('weekly-review-unread-dot')).toBeVisible()

  // 位置：header 之下、消息滚动区之外（打开即可见，不依赖滚动）。
  const layout = await page.evaluate(() => {
    const header = document.querySelector('header')
    const bannerEl = document.querySelector('[data-testid="weekly-review-banner"]')
    const log = document.querySelector('[role="log"]')
    return {
      headerBottom: header ? header.getBoundingClientRect().bottom : 0,
      bannerTop: bannerEl ? bannerEl.getBoundingClientRect().top : 0,
      bannerBottom: bannerEl ? bannerEl.getBoundingClientRect().bottom : 0,
      logTop: log ? log.getBoundingClientRect().top : 0,
      overflow: document.documentElement.scrollWidth - window.innerWidth,
    }
  })
  expect(layout.bannerTop).toBeGreaterThanOrEqual(layout.headerBottom - 1)
  expect(layout.bannerBottom).toBeLessThanOrEqual(layout.logTop + 2)
  expect(layout.overflow).toBeLessThanOrEqual(1)
  if (process.env.WEEKLY_REVIEW_SHOTS) {
    await page.waitForTimeout(450)
    await page.screenshot({ path: path.join(SHOTS_DIR, 'weekly-review-desktop-banner.png') })
  }
})

test('2. 点击 Banner：面板展示完整统计 / 中性环比 / 七日足迹；POST seen 一次后 Banner 收起、未读点消失', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByRole('heading', { name: '回顾', exact: true })).toBeVisible()
  // 解释性描述不再可见（只保留 sr-only 语义，见用例 10）。
  await expect(sheet.getByText('每一周，都值得被轻轻翻过。')).toHaveCount(0)

  // 文案清理：英文装饰 / 编号 / 印章 / 小标题 / 页脚 / 说明段都不再出现。
  for (const removed of [
    'Weekly Review',
    'In the Margins',
    'Seven Days',
    'Earlier Weeks',
    'Expense',
    'Exercise',
    'Sleep',
    'Work Log',
    'Also Noted',
    '还有这些',
    '一周一周，轻轻记下',
    '从周一到周日',
    '每一周，都值得被轻轻翻过',
    '2026 年',
    '2026 ·',
    'W51',
  ]) {
    await expect(sheet).not.toContainText(removed)
  }

  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('12.14 – 12.20')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。')

  // 固定展示：支出 / 锻炼
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-main-stats')).toContainText('8 笔记录')
  await expect(sheet.getByTestId('weekly-trend-expense')).toContainText('比前一周多 ¥36.00')
  await expect(sheet.getByTestId('weekly-trend-expense')).toHaveAttribute('data-direction', 'up')
  await expect(sheet.getByTestId('weekly-review-exercise')).toContainText(/128\s*分钟/)
  await expect(sheet.getByTestId('weekly-review-main-stats')).toContainText('3 次锻炼')
  await expect(sheet.getByTestId('weekly-trend-exercise')).toContainText('比前一周多 28 分钟')

  // 有数据才展示：睡眠 / 工作日志 / 其它
  await expect(sheet.getByTestId('weekly-review-sleep')).toContainText(/7\.2\s*小时/)
  await expect(sheet.getByTestId('weekly-review-sleep')).toContainText('平均每晚 · 6 晚')
  await expect(sheet.getByTestId('weekly-trend-sleep')).toContainText('比前一周多 0.4 小时')
  await expect(sheet.getByTestId('weekly-review-worklog')).toContainText(/2\s*条/)
  await expect(sheet.getByTestId('weekly-review-worklog')).toContainText('记下 7 件事项')
  await expect(sheet.getByTestId('weekly-review-other')).toContainText('阅读 2 次')

  // 七日足迹：周一至周日 7 条，日期 / 条数 / 支出都有可访问文本
  const footprint = sheet.getByRole('list', { name: '七日足迹：周一至周日每日记录条数与支出' })
  await expect(footprint).toBeVisible()
  await expect(footprint.getByRole('listitem')).toHaveCount(7)
  await expect(sheet.getByTestId('weekly-footprint-total')).toHaveText('共 11 条记录')
  await expect(sheet.getByTestId('weekly-day-0')).toHaveAttribute('aria-label', '12.14 周一，2 条记录，支出 ¥35.00')
  await expect(sheet.getByTestId('weekly-day-3')).toHaveAttribute('aria-label', '12.17 周四，0 条记录，没有支出')
  await expect(sheet.getByTestId('weekly-day-6')).toHaveAttribute('aria-label', '12.20 周日，2 条记录，支出 ¥100.00')

  // 往期不含当前周
  const archive = sheet.getByTestId('weekly-review-archive')
  await expect(archive.getByTestId('weekly-past-item')).toHaveCount(2)
  await expect(archive.locator('[data-week="2026-12-14"]')).toHaveCount(0)
  const archiveWeeks = await archive.getByTestId('weekly-past-item').evaluateAll((els) =>
    els.map((el) => el.getAttribute('data-week')),
  )
  expect(archiveWeeks).toEqual(['2026-12-07', '2026-11-30'])
  // 往期条目只留日期范围 + 摘要，不再带 W50 之类的周序号小字。
  await expect(archive.getByTestId('weekly-past-item').nth(0)).not.toContainText(/W\d{2}/)
  await expect(archive.getByTestId('weekly-past-item').nth(1)).not.toContainText(/W\d{2}/)

  // 打开即标记已读：POST 恰好一次，带 Authorization
  await expect.poll(() => api.seenRequests.length).toBe(1)
  expect(api.seenRequests[0].weekStart).toBe('2026-12-14')
  expect(api.seenRequests[0].method).toBe('POST')
  expect(api.seenRequests[0].authorization).toBe(`Bearer ${TOKEN}`)

  // 已读后 Banner 收起、页头未读点消失；面板仍可正常阅读
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(trigger).toHaveAttribute('aria-label', '回顾')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  if (process.env.WEEKLY_REVIEW_SHOTS) {
    await page.waitForTimeout(650)
    await page.screenshot({ path: path.join(SHOTS_DIR, 'weekly-review-desktop-sheet.png') })
  }

  // 关闭后焦点回到页头「回顾」入口（Banner 已卸载，默认还原会落空）
  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
})

test('3. 页头「回顾」随时可开：空周显示温和空状态、无 Banner、不 POST seen', async ({ page }) => {
  const api = await setupWeeklyApp(page, { current: null, reviews: [] })

  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(trigger).toHaveAttribute('aria-label', '回顾')
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)

  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  const empty = sheet.getByTestId('weekly-review-empty')
  await expect(empty).toBeVisible()
  // 空状态只留一行「上周没有记录」：旧的「这一页，先留白」与长句都不再出现。
  await expect(empty).toHaveText('上周没有记录')
  await expect(sheet).not.toContainText('这一页，先留白')
  await expect(sheet).not.toContainText('上周还没有记录')
  await expect(sheet).not.toContainText('本周记下的第一笔')
  await expect(sheet.getByTestId('weekly-review-error')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-past-item')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-archive')).toContainText('暂无往期')
  await expect(sheet).not.toContainText('更早的周记')
  await expect(sheet).not.toContainText('慢慢叠起来')
  expect(api.seenRequests).toEqual([])

  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
})

test('4. 空周但有往期：当前区显示空状态，往期仍可点开查看；历史周 seenAt=null 不显示未读', async ({ page }) => {
  const api = await setupWeeklyApp(page, { current: null, reviews: [previousReview(), olderReview()] })

  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'false')

  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-empty')).toBeVisible()
  await expect(sheet.getByTestId('weekly-past-item')).toHaveCount(2)
  // 历史周（seenAt 仍为 null）不产生任何未读点 / 未读文案
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-archive')).not.toContainText('未读')
  await expect(sheet.getByTestId('weekly-review-archive')).not.toContainText('正在看')

  await sheet.locator('[data-week="2026-11-30"]').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-11-30')
  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('11.30 – 12.06')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥88.00，写下 1 条工作日志。')
  await expect(sheet.getByTestId('weekly-review-worklog')).toContainText('记下 3 件事项')
  await expect(sheet.getByTestId('weekly-review-sleep')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-other')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-back-to-current')).toBeVisible()
  expect(api.seenRequests).toEqual([])

  await sheet.getByTestId('weekly-back-to-current').click()
  await expect(sheet.getByTestId('weekly-review-empty')).toBeVisible()
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)

  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
})

test('5. 往期回顾：不含当前周；切换历史详情、隐藏无数据板块与缺失环比、可返回当前', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
  })

  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'true')
  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('12.14 – 12.20')

  const archive = sheet.getByTestId('weekly-review-archive')
  const items = archive.getByTestId('weekly-past-item')
  await expect(items).toHaveCount(2)
  await expect(archive.locator('[data-week="2026-12-14"]')).toHaveCount(0)
  await expect(items.nth(0)).toHaveAttribute('data-week', '2026-12-07')
  await expect(items.nth(1)).toHaveAttribute('data-week', '2026-11-30')
  await expect(items.nth(0)).toContainText('12.07 – 12.13')
  await expect(items.nth(0)).toContainText('这一周你花了 ¥320.00，锻炼了 2 次、共 100 分钟。')
  await expect(sheet.locator('[data-testid="weekly-past-item"][aria-current="true"]')).toHaveCount(0)

  // 打开即标记当前周已读（仅一次）
  await expect.poll(() => api.seenRequests.length).toBe(1)
  expect(api.seenRequests[0].weekStart).toBe('2026-12-14')

  // 切到上一周
  await items.nth(0).click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-07')
  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('12.07 – 12.13')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥320.00，锻炼了 2 次、共 100 分钟。')
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥320.00')
  await expect(sheet.getByTestId('weekly-review-exercise')).toContainText(/100\s*分钟/)
  await expect(sheet.getByTestId('weekly-review-main-stats')).toContainText('2 次锻炼')
  // 上一周没有环比 → 不显示趋势；没有睡眠 / 工作日志 / 其它 → 整段不渲染
  await expect(sheet.getByTestId('weekly-trend-expense')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-trend-exercise')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-sleep')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-worklog')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-other')).toHaveCount(0)
  // 切换后回到顶部，能立刻看到日期与返回按钮
  await expect(sheet.getByTestId('weekly-review-range')).toBeInViewport()
  await expect(sheet.getByTestId('weekly-back-to-current')).toBeVisible()
  await expect(items.nth(0)).toHaveAttribute('aria-current', 'true')
  await expect(items.nth(0)).toHaveAttribute('data-active', 'true')
  await expect(items.nth(0)).toContainText('正在看')
  expect(api.seenRequests).toHaveLength(1)

  // 切到更早一周：只有工作日志，无睡眠 / 其它；锻炼为 0 仍展示
  await items.nth(1).click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-11-30')
  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('11.30 – 12.06')
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥88.00')
  await expect(sheet.getByTestId('weekly-review-exercise')).toContainText(/0\s*分钟/)
  await expect(sheet.getByTestId('weekly-review-main-stats')).toContainText('这一周没有锻炼记录')
  await expect(sheet.getByTestId('weekly-review-worklog')).toContainText('记下 3 件事项')
  await expect(sheet.getByTestId('weekly-review-sleep')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-other')).toHaveCount(0)
  await expect(items.nth(1)).toHaveAttribute('aria-current', 'true')
  expect(api.seenRequests).toHaveLength(1)

  // 返回当前回顾
  await sheet.getByTestId('weekly-back-to-current').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-14')
  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('12.14 – 12.20')
  await expect(sheet.getByTestId('weekly-back-to-current')).toHaveCount(0)
  expect(api.seenRequests).toHaveLength(1)
})

test('6. 接口失败：面板显示错误 + 重试，不阻塞聊天；重试成功后恢复详情', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
    failCurrent: true,
  })

  // 回顾失败不影响首屏：无 Banner、无未读点、无全局登出 / 错误 toast
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(page.getByText('登录状态已失效，请重新登录。')).toHaveCount(0)

  // 聊天照常加载，输入框可输入
  const composer = page.getByLabel('给一寸发消息')
  await expect(composer).toBeVisible()
  await composer.fill('今天跑步 30 分钟')
  await expect(composer).toHaveValue('今天跑步 30 分钟')
  expect(api.chatRequests).toBeGreaterThanOrEqual(1)

  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  await expect.poll(() => api.currentRequests).toBeGreaterThanOrEqual(2)

  const errorBox = sheet.getByTestId('weekly-review-error')
  await expect(errorBox).toBeVisible()
  await expect(errorBox).toContainText('回顾暂时没有加载出来')
  await expect(errorBox).toContainText(ERROR_MESSAGE)
  // 错误页不再附带安慰句；错误标题、具体错误信息与重试按钮保留。
  await expect(errorBox).not.toContainText('回顾读不出来时')
  await expect(errorBox).not.toContainText('聊天和记录都不受影响')
  await expect(errorBox.getByTestId('weekly-review-retry')).toContainText('重试')
  await expect(sheet.getByTestId('weekly-review-empty')).toHaveCount(0)
  // 错误态下仍不出现 Banner（current 未成功加载，不假装有回顾）
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)

  const retry = sheet.getByTestId('weekly-review-retry')
  await expect(retry).toHaveAttribute('aria-label', '重试加载回顾')

  api.failCurrent = false
  await retry.click()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-error')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  // 重试成功且当前未读 → 正常标记已读
  await expect.poll(() => api.seenRequests.length).toBe(1)

  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  // 聊天未受影响：草稿还在、输入框仍可用
  await expect(composer).toHaveValue('今天跑步 30 分钟')
  await expect(composer).toBeEnabled()
})

test('7. 标记已读失败：Banner 保留未读、面板可读；本次不反复重试，再次打开会重试并成功收起', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
    seenResponses: [{ status: 500, body: { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } } }],
  })

  const banner = page.getByTestId('weekly-review-banner')
  await expect(banner).toBeVisible()
  await banner.click()

  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect.poll(() => api.seenRequests.length).toBe(1)

  // 失败：未读保留，但回顾内容照常可读，并给出不打断阅读的提示
  const seenNotice = sheet.getByTestId('weekly-seen-notice')
  await expect(seenNotice).toBeVisible()
  await expect(seenNotice).toContainText('已读状态未同步')
  await expect(seenNotice).not.toContainText('已读状态暂时没有同步成功')
  await expect(seenNotice).not.toContainText('回顾内容不受影响')
  await expect(seenNotice.getByTestId('weekly-seen-retry')).toHaveText('再试一次')
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(1)
  await expect(trigger).toHaveAttribute('data-unread', 'true')
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(1)

  // 本次打开不自动反复 POST
  await page.waitForTimeout(300)
  expect(api.seenRequests).toHaveLength(1)

  // 关闭：Banner 仍在、未读点仍在
  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await expect(banner).toBeVisible()
  await expect(page.getByTestId('weekly-review-unread-dot')).toBeVisible()
  await expect(trigger).toBeFocused()

  // 再次打开 → 重试 POST → 成功收起
  await banner.click()
  await expect.poll(() => api.seenRequests.length).toBe(2)
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-seen-notice')).toHaveCount(0)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)
  await page.waitForTimeout(300)
  expect(api.seenRequests).toHaveLength(2)

  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
})

test('8. 390px 手机：页头只有品牌+菜单按钮；长昵称 / 长文案 / 大金额下 Banner 与面板都不横向溢出', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)

  const longReview = currentReview({
    summary:
      '这一周你花了 ¥12,345.60，锻炼了 12 次、共 1,280.5 分钟，睡了 7 晚、平均 8.2 小时，写下 4 条工作日志，还记下了一项名字比较长的其它记录 12 次。',
    expense: { total: '12345.60', currency: 'CNY', count: 21, previous: { total: '9999.00', count: 12 } },
    exercise: { count: 12, minutes: '1280.5', previous: { count: 8, minutes: '1000' } },
    sleep: { nights: 7, averageHours: '8.2', previous: { nights: 6, averageHours: '7.1' } },
    workLog: { entries: 4, tasks: 18 },
    otherKinds: [
      { kind: 'long_named_kind', name: '一项名字比较长的其它记录种类', count: 12 },
      { kind: 'reading', name: '阅读', count: 3 },
    ],
  })
  const api = await setupWeeklyApp(page, {
    current: longReview,
    reviews: [longReview, previousReview(), olderReview()],
    displayName: '一个名字特别特别长的验收用户',
  })

  // 页头：手机只留品牌「一寸」+ 唯一的菜单按钮；桌面四件套仍在 DOM 但隐藏。
  const menuTrigger = page.getByTestId('mobile-menu-trigger')
  await expect(menuTrigger).toBeVisible()
  await expect(menuTrigger).toHaveAttribute('aria-label', '打开菜单，有未读内容')
  await expect(menuTrigger).toHaveAttribute('aria-haspopup', 'dialog')
  await expect(page.getByTestId('mobile-menu-unread-dot')).toBeVisible()
  await expect(page.getByTestId('mobile-menu-unread-dot')).toHaveAttribute('aria-hidden', 'true')
  await expect(page.locator('header button:visible')).toHaveCount(1)
  await expect(page.locator('header button:visible')).toHaveAttribute('data-testid', 'mobile-menu-trigger')
  expect((await page.locator('header').innerText()).trim()).toBe('一寸')
  await expect(page.locator('header h1')).toHaveText('一寸')
  await expect(page.getByTestId('weekly-review-trigger')).toBeHidden()
  await expect(page.getByRole('button', { name: /^通知，/ })).toBeHidden()
  await expect(page.getByRole('button', { name: '退出登录' })).toBeHidden()
  await expect(page.locator('header [title^="当前账号："]')).toBeHidden()

  const banner = page.getByTestId('weekly-review-banner')
  await expect(banner).toBeVisible()
  await expect(banner).toContainText('¥12,345.60')
  if (process.env.WEEKLY_REVIEW_SHOTS) {
    await page.waitForTimeout(450)
    await page.screenshot({ path: path.join(SHOTS_DIR, 'weekly-review-mobile-banner.png') })
  }

  const collect = async () =>
    page.evaluate(() => {
      const rect = (el: Element | null) => {
        if (!el) return null
        const r = el.getBoundingClientRect()
        return { left: r.left, right: r.right, width: r.width }
      }
      const header = document.querySelector('header')
      const sheet = document.querySelector('[data-testid="weekly-review-sheet"]')
      const scroll = sheet ? sheet.querySelector('.chat-scroll') : null
      return {
        docOverflow: document.documentElement.scrollWidth - window.innerWidth,
        bodyOverflow: document.body.scrollWidth - window.innerWidth,
        headerOverflow: header ? header.scrollWidth - header.clientWidth : 0,
        trigger: rect(document.querySelector('[data-testid="mobile-menu-trigger"]')),
        banner: rect(document.querySelector('[data-testid="weekly-review-banner"]')),
        sheet: rect(sheet),
        sheetOverflow: sheet ? sheet.scrollWidth - sheet.clientWidth : 0,
        scrollOverflow: scroll ? scroll.scrollWidth - scroll.clientWidth : 0,
        detail: rect(document.querySelector('[data-testid="weekly-review-detail"]')),
        expense: rect(document.querySelector('[data-testid="weekly-review-expense"]')),
        days: Array.from(document.querySelectorAll('.weekly-day')).map((el) => rect(el)),
        past: Array.from(document.querySelectorAll('[data-testid="weekly-past-item"]')).map((el) => rect(el)),
        buttons: Array.from(document.querySelectorAll('[data-testid="weekly-review-sheet"] button')).map((el) => rect(el)),
      }
    })

  // 关闭面板时的首屏：文档、页头、Banner 都在 390 内
  const before = await collect()
  expect(before.docOverflow).toBeLessThanOrEqual(1)
  expect(before.bodyOverflow).toBeLessThanOrEqual(1)
  expect(before.headerOverflow).toBeLessThanOrEqual(1)
  expect(before.trigger).not.toBeNull()
  expect(before.banner).not.toBeNull()
  expect(before.trigger!.left).toBeGreaterThanOrEqual(0)
  expect(before.trigger!.right).toBeLessThanOrEqual(391)
  expect(before.trigger!.width).toBeGreaterThanOrEqual(40)
  expect(before.banner!.left).toBeGreaterThanOrEqual(0)
  expect(before.banner!.right).toBeLessThanOrEqual(391)

  // 打开面板：手机从菜单进入「回顾」；抽屉全宽、内容单列可换行、七日足迹与往期项都在屏内
  const menu = await openMobileMenu(page)
  await menu.getByTestId('mobile-menu-weekly').click()
  await expect(menu).toHaveCount(0)
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-expense')).toContainText('¥12,345.60')
  await expect.poll(() => api.seenRequests.length).toBe(1)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  // 抽屉有 500ms 的滑入动画；等动画结束再量真实布局，避免量到 transform 中的中间帧。
  await page.waitForTimeout(650)

  const inside = await collect()
  expect(inside.docOverflow).toBeLessThanOrEqual(1)
  expect(inside.bodyOverflow).toBeLessThanOrEqual(1)
  expect(inside.sheet).not.toBeNull()
  expect(inside.sheet!.left).toBeGreaterThanOrEqual(0)
  expect(inside.sheet!.right).toBeLessThanOrEqual(391)
  expect(inside.sheetOverflow).toBeLessThanOrEqual(1)
  expect(inside.scrollOverflow).toBeLessThanOrEqual(1)
  expect(inside.detail).not.toBeNull()
  expect(inside.detail!.left).toBeGreaterThanOrEqual(inside.sheet!.left)
  expect(inside.detail!.right).toBeLessThanOrEqual(inside.sheet!.right + 1)
  expect(inside.expense).not.toBeNull()
  expect(inside.expense!.right).toBeLessThanOrEqual(inside.sheet!.right)
  expect(inside.days).toHaveLength(7)
  for (const day of inside.days) {
    expect(day).not.toBeNull()
    expect(day!.left).toBeGreaterThanOrEqual(inside.sheet!.left)
    expect(day!.right).toBeLessThanOrEqual(inside.sheet!.right + 1)
    expect(day!.width).toBeGreaterThan(10)
  }
  expect(inside.past).toHaveLength(2)
  for (const item of inside.past) {
    expect(item).not.toBeNull()
    expect(item!.left).toBeGreaterThanOrEqual(inside.sheet!.left)
    expect(item!.right).toBeLessThanOrEqual(inside.sheet!.right + 1)
  }
  expect(inside.buttons.length).toBeGreaterThan(0)
  for (const button of inside.buttons) {
    expect(button).not.toBeNull()
    expect(button!.left).toBeGreaterThanOrEqual(-1)
    expect(button!.right).toBeLessThanOrEqual(391)
  }

  if (process.env.WEEKLY_REVIEW_SHOTS) {
    await page.waitForTimeout(450)
    await page.screenshot({ path: path.join(SHOTS_DIR, 'weekly-review-mobile-sheet.png') })
  }

  // 往期详情同样不溢出
  await sheet.locator('[data-week="2026-12-07"]').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-07')
  const past = await collect()
  expect(past.docOverflow).toBeLessThanOrEqual(1)
  expect(past.sheetOverflow).toBeLessThanOrEqual(1)
  expect(past.scrollOverflow).toBeLessThanOrEqual(1)
  expect(past.detail).not.toBeNull()
  expect(past.detail!.right).toBeLessThanOrEqual(past.sheet!.right + 1)
  expect(past.days).toHaveLength(7)

  await context.close()
})

test('9. 已读（seenAt 非空）：首屏不出现 Banner、页头无未读点；打开面板不重复 POST seen', async ({ page }) => {
  const seen = currentReview({ seenAt: '2026-12-21T01:30:00.000Z' })
  const api = await setupWeeklyApp(page, {
    current: seen,
    reviews: [seen, previousReview(), olderReview()],
  })

  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(trigger).toHaveAttribute('aria-label', '回顾')
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)

  // 等 current 真正加载完再断言“首屏没有 Banner”，避免只是尚未加载完。
  await expect.poll(() => api.currentRequests).toBeGreaterThanOrEqual(1)
  await expect.poll(() => api.historyRequests).toBeGreaterThanOrEqual(1)
  await page.waitForTimeout(200)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)

  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  await page.waitForTimeout(200)
  expect(api.seenRequests).toEqual([])

  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
})

test('10. 可访问性：未读名称、SheetTitle/Description、七日 aria-label、键盘 Enter 打开 / Esc 关闭回焦', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
  })

  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('aria-label', '回顾，有未读的上周回顾')
  await expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')

  const banner = page.getByTestId('weekly-review-banner')
  await expect(banner).toHaveAttribute(
    'aria-label',
    /^12\.14 – 12\.20 的上周回顾：这一周你花了 ¥356\.00，锻炼了 3 次、共 128 分钟.*翻开查看。$/,
  )
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveAttribute('aria-hidden', 'true')

  // 键盘打开（不点 Banner）
  await trigger.focus()
  await page.keyboard.press('Enter')
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet).toHaveAttribute('role', 'dialog')

  // SheetTitle / SheetDescription 语义关联
  const labelledBy = await sheet.getAttribute('aria-labelledby')
  const describedBy = await sheet.getAttribute('aria-describedby')
  expect(labelledBy).toBeTruthy()
  expect(describedBy).toBeTruthy()
  await expect(page.locator(`[id="${labelledBy}"]`)).toHaveText('回顾')
  // 描述只剩屏幕阅读器可读的「每周回顾」，不再有可见的解释句。
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveText('每周回顾')
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveClass(/sr-only/)
  await expect(sheet).not.toContainText('每一周，都值得被轻轻翻过')

  // 七日足迹：ol（列表）+ 每日 aria-label（日期、条数、支出），不只靠柱高 / 颜色
  const footprint = sheet.getByRole('list', { name: '七日足迹：周一至周日每日记录条数与支出' })
  await expect(footprint).toBeVisible()
  await expect(footprint.getByRole('listitem')).toHaveCount(7)
  await expect(page.getByRole('listitem', { name: '12.14 周一，2 条记录，支出 ¥35.00' })).toHaveCount(1)
  await expect(page.getByRole('listitem', { name: '12.17 周四，0 条记录，没有支出' })).toHaveCount(1)
  await expect(page.getByRole('listitem', { name: '12.20 周日，2 条记录，支出 ¥100.00' })).toHaveCount(1)

  // 往期项有清晰可访问名称
  await expect(sheet.getByRole('button', { name: /^查看 12\.07 – 12\.13 的回顾：/ })).toBeVisible()

  // Esc 关闭；焦点回到页头「回顾」入口
  await expect.poll(() => api.seenRequests.length).toBe(1)
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
})

test('11. 跨周轮询：60s 后 current 切到新一周（未读），上一周进入往期并刷新历史', async ({ page }) => {
  await page.clock.install()

  const first = currentReview()
  const next = nextReview()
  const api = await setupWeeklyApp(page, {
    current: first,
    reviews: [first, previousReview(), olderReview()],
  })

  const banner = page.getByTestId('weekly-review-banner')
  await expect(banner).toContainText('12.14 – 12.20')
  const currentBefore = api.currentRequests
  const historyBefore = api.historyRequests

  // 服务端进入新的一周：current 与历史列表都变了
  api.current = next
  api.reviews = [next, first, previousReview(), olderReview()]
  await page.clock.fastForward(60_000)

  await expect.poll(() => api.currentRequests).toBeGreaterThan(currentBefore)
  await expect(banner).toBeVisible()
  await expect(banner).toContainText('12.21 – 12.27')
  await expect(banner).toContainText('这一周你花了 ¥102.50，读了 2 次书。')
  // 周次变化后必须同时补刷历史，上一周才能进入往期
  await expect.poll(() => api.historyRequests).toBeGreaterThan(historyBefore)

  await banner.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-range')).toHaveText('12.21 – 12.27')
  const items = sheet.getByTestId('weekly-past-item')
  await expect(items).toHaveCount(3)
  await expect(sheet.getByTestId('weekly-review-archive').locator('[data-week="2026-12-21"]')).toHaveCount(0)
  await expect(items.nth(0)).toHaveAttribute('data-week', '2026-12-14')
  // 打开面板标记的是新一周
  await expect.poll(() => api.seenRequests.length).toBe(1)
  expect(api.seenRequests[0].weekStart).toBe('2026-12-21')
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
})

test('12. 加载中：打开面板显示骨架，current 返回后替换为回顾详情', async ({ page }) => {
  let release: () => void = () => undefined
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const api = await setupWeeklyApp(page, { current: currentReview(), reviews: [], holdCurrent: gate })

  const trigger = page.getByTestId('weekly-review-trigger')
  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()

  const loading = sheet.getByTestId('weekly-review-loading')
  await expect(loading).toBeVisible()
  await expect(loading).toHaveAttribute('role', 'status')
  await expect(loading).toContainText('正在翻开上周的回顾…')
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveCount(0)

  release()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-loading')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  await expect.poll(() => api.seenRequests.length).toBe(1)
})

test('13. 回顾接口 401 只静默失败：不触发全局登出 / 失效提示，聊天与通知照常', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview()],
    currentUnauthorized: true,
  })

  await expect.poll(() => api.currentRequests).toBeGreaterThanOrEqual(1)
  await expect.poll(() => api.chatRequests).toBeGreaterThanOrEqual(1)
  await expect.poll(() => api.notificationsRequests).toBeGreaterThanOrEqual(1)
  await page.waitForTimeout(250)

  // 仍在登录态：退出按钮在，未出现“登录状态已失效”的全局提示或登录弹窗。
  await expect(page.getByRole('button', { name: '退出登录' })).toBeVisible()
  await expect(page.getByRole('button', { name: '登录 / 注册' })).toHaveCount(0)
  await expect(page.getByText('登录状态已失效，请重新登录。')).toHaveCount(0)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  await expect(page.getByLabel('给一寸发消息')).toBeVisible()
})

test('14. 在途 GET 晚于已读 POST 返回：本地已读不回退，Banner 保持收起、无未读点', async ({ page }) => {
  let release: () => void = () => undefined
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview()],
  })

  const banner = page.getByTestId('weekly-review-banner')
  await expect(banner).toBeVisible()

  // 让打开面板触发的 refresh GET 挂起，并返回「旧 seenAt=null」的快照。
  api.currentGate = gate
  await banner.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect.poll(() => api.seenRequests.length).toBe(1)
  await expect.poll(() => api.currentRequests).toBeGreaterThanOrEqual(2)

  // POST 已成功：Banner 收起、未读点消失。
  await expect(banner).toHaveCount(0)
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(trigger).toHaveAttribute('aria-label', '回顾')

  // 释放晚到的旧 GET：响应仍是 seenAt=null，但本地已读不得被覆盖回未读。
  release()
  await page.waitForTimeout(350)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(trigger).toHaveAttribute('aria-label', '回顾')
  await expect(page.getByTestId('weekly-review-unread-dot')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
})

test('15. 已读失败后点面板「刷新」：显式刷新会重试标记已读，成功后 Banner 收起', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview()],
    seenResponses: [{ status: 500, body: { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } } }],
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-seen-notice')).toBeVisible()
  await expect.poll(() => api.seenRequests.length).toBe(1)
  await expect(page.getByTestId('weekly-review-banner')).toBeVisible()

  // 显式刷新：清掉本次打开的失败防抖，GET 成功后自动重试 POST seen。
  await sheet.getByTestId('weekly-refresh').click()
  await expect.poll(() => api.seenRequests.length).toBe(2)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-seen-notice')).toHaveCount(0)
  await expect(page.getByTestId('weekly-review-trigger')).toHaveAttribute('aria-label', '回顾')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
})

// ---------------------------------------------------------------------------
// 移动端头部与底部菜单（<640px）
// ---------------------------------------------------------------------------

test('16. 390px 移动端头部：登录后只留品牌「一寸」与唯一菜单按钮；未读圆点与 aria-label 正确', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview()],
    notifications: [],
  })

  // 等回顾与通知的首轮数据都回来，未读状态稳定后再断言。
  await expect.poll(() => api.currentRequests).toBeGreaterThanOrEqual(1)
  await expect.poll(() => api.notificationsRequests).toBeGreaterThanOrEqual(1)

  const trigger = page.getByTestId('mobile-menu-trigger')
  await expect(trigger).toBeVisible()
  await expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
  await expect(trigger).toHaveAttribute('data-unread', 'true')
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单，有未读内容')
  const dot = page.getByTestId('mobile-menu-unread-dot')
  await expect(dot).toBeVisible()
  await expect(dot).toHaveAttribute('aria-hidden', 'true')

  // 菜单按钮够大（≥44px）且圆点在按钮内侧右上角，不撑出页头。
  const geometry = await page.evaluate(() => {
    const header = document.querySelector('header')!
    const triggerEl = document.querySelector('[data-testid="mobile-menu-trigger"]')!
    const dotEl = document.querySelector('[data-testid="mobile-menu-unread-dot"]')!
    const t = triggerEl.getBoundingClientRect()
    const d = dotEl.getBoundingClientRect()
    const h = header.getBoundingClientRect()
    return {
      triggerLeft: t.left,
      triggerRight: t.right,
      triggerTop: t.top,
      triggerBottom: t.bottom,
      triggerWidth: t.width,
      triggerHeight: t.height,
      dotLeft: d.left,
      dotRight: d.right,
      dotTop: d.top,
      dotBottom: d.bottom,
      headerRight: h.right,
    }
  })
  expect(geometry.triggerLeft).toBeGreaterThanOrEqual(0)
  expect(geometry.triggerRight).toBeLessThanOrEqual(390)
  expect(geometry.triggerWidth).toBeGreaterThanOrEqual(44)
  expect(geometry.triggerHeight).toBeGreaterThanOrEqual(44)
  expect(geometry.dotLeft).toBeGreaterThanOrEqual(geometry.triggerLeft)
  expect(geometry.dotRight).toBeLessThanOrEqual(geometry.triggerRight)
  expect(geometry.dotTop).toBeGreaterThanOrEqual(geometry.triggerTop)
  expect(geometry.dotBottom).toBeLessThanOrEqual(geometry.triggerBottom)
  expect(geometry.triggerRight).toBeLessThanOrEqual(geometry.headerRight)

  // 页头可见控件只有品牌与菜单按钮；桌面四件套仍在 DOM 中但不可见（display:none，也不可聚焦）。
  await expect(page.locator('header button:visible')).toHaveCount(1)
  await expect(page.locator('header button:visible')).toHaveAttribute('data-testid', 'mobile-menu-trigger')
  await expect(page.locator('header h1')).toHaveText('一寸')
  expect((await page.locator('header').innerText()).trim()).toBe('一寸')
  await expect(page.getByTestId('weekly-review-trigger')).toBeHidden()
  await expect(page.getByRole('button', { name: /^通知，/ })).toBeHidden()
  await expect(page.getByRole('button', { name: '退出登录' })).toBeHidden()
  await expect(page.locator('header [title^="当前账号："]')).toBeHidden()

  const overflow = await page.evaluate(() => {
    const header = document.querySelector('header')
    return {
      doc: document.documentElement.scrollWidth - window.innerWidth,
      body: document.body.scrollWidth - window.innerWidth,
      header: header ? header.scrollWidth - header.clientWidth : 0,
    }
  })
  expect(overflow.doc).toBeLessThanOrEqual(1)
  expect(overflow.body).toBeLessThanOrEqual(1)
  expect(overflow.header).toBeLessThanOrEqual(1)

  await context.close()
})

test('17. 390px 移动端菜单：用户名/@username/回顾/通知/退出齐全；点回顾开面板并标记已读，关闭回焦菜单按钮', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
    displayName: '周记验收',
    notifications: [],
  })

  const trigger = page.getByTestId('mobile-menu-trigger')
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单，有未读内容')
  await expect(page.getByTestId('mobile-menu-unread-dot')).toBeVisible()

  const menu = await openMobileMenu(page)
  await expect(menu).toHaveAttribute('role', 'dialog')
  await expect(trigger).toHaveAttribute('aria-expanded', 'true')

  // SheetTitle = displayName，下一行 @username；描述只有 sr-only 的「菜单」。
  await expect(menu.getByRole('heading', { name: '周记验收' })).toBeVisible()
  await expect(menu).toContainText('@weekly_e2e')
  await expect(menu.getByTestId('mobile-menu-weekly')).toContainText('回顾')
  await expect(menu.getByTestId('mobile-menu-weekly-unread')).toHaveText('新')
  await expect(menu.getByTestId('mobile-menu-notifications')).toContainText('通知')
  await expect(menu.getByTestId('mobile-menu-notifications-badge')).toHaveCount(0)
  await expect(menu.getByTestId('mobile-menu-logout')).toContainText('退出登录')
  await expect(menu.getByTestId('mobile-menu-logout')).toBeEnabled()
  await expect(menu.getByTestId('mobile-menu-logout')).toHaveAttribute('data-tone', 'danger')
  await expect(menu.getByTestId('mobile-menu-weekly')).toHaveAttribute('data-unread', 'true')
  await expect(menu.getByTestId('mobile-menu-notifications')).toHaveAttribute('data-unread', 'false')

  const labelledBy = await menu.getAttribute('aria-labelledby')
  const describedBy = await menu.getAttribute('aria-describedby')
  expect(labelledBy).toBeTruthy()
  expect(describedBy).toBeTruthy()
  await expect(page.locator(`[id="${labelledBy}"]`)).toHaveText('周记验收')
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveText('菜单')
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveClass(/sr-only/)

  // 不出现说明句 / 英文小字：除 @username 外没有拉丁字母。
  const menuText = await menu.innerText()
  expect(menuText).toContain('@weekly_e2e')
  expect(menuText.replace('@weekly_e2e', '')).not.toMatch(/[A-Za-z]/)
  for (const removed of ['每一周', 'Weekly Review', '菜单说明', '管理账号', '轻触']) {
    await expect(menu).not.toContainText(removed)
  }

  // 打开后焦点进入面板内的第一个可操作元素（关闭按钮），可键盘操作。
  const closeButton = menu.getByRole('button', { name: '关闭菜单' })
  await expect(closeButton).toBeVisible()
  await expect(closeButton).toBeFocused()
  if (process.env.WEEKLY_REVIEW_SHOTS) {
    await page.waitForTimeout(550)
    await page.screenshot({ path: path.join(SHOTS_DIR, 'weekly-review-mobile-menu.png') })
  }

  // 点「回顾」：菜单先关，回顾面板打开，POST seen 恰好一次，Banner 收起。
  await menu.getByTestId('mobile-menu-weekly').click()
  await expect(menu).toHaveCount(0)
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  // 选择菜单动作后焦点应进入新面板，而不是被菜单关闭时抢回旧触发器。
  await expect(trigger).not.toBeFocused()
  expect(
    await page.evaluate(() => Boolean(document.querySelector('[data-testid="weekly-review-sheet"]')?.contains(document.activeElement))),
  ).toBe(true)
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect.poll(() => api.seenRequests.length).toBe(1)
  expect(api.seenRequests[0]).toMatchObject({ weekStart: '2026-12-14', method: 'POST' })
  expect(api.seenRequests[0].authorization).toBe(`Bearer ${TOKEN}`)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)

  // 关闭面板（Esc）：<640px 焦点回到菜单按钮，而不是隐藏的桌面「回顾」入口。
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()
  await expect(trigger).toBeFocused()
  await expect(trigger).not.toHaveAttribute('aria-expanded', 'true')

  // 已读后：菜单按钮不再有未读点，aria-label 回到「打开菜单」。
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(page.getByTestId('mobile-menu-unread-dot')).toHaveCount(0)
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单')

  // 再开菜单：「新」标记消失，回顾恢复为无未读状态。
  const menuAgain = await openMobileMenu(page)
  await expect(menuAgain.getByTestId('mobile-menu-weekly-unread')).toHaveCount(0)
  await expect(menuAgain.getByTestId('mobile-menu-weekly')).toHaveAttribute('data-unread', 'false')
  await page.keyboard.press('Escape')
  await expect(menuAgain).toHaveCount(0)
  await expect(trigger).toBeFocused()

  await context.close()
})

test('18. 390px 菜单通知：未读数 >99 显示 99+；点通知关菜单并打开通知面板，刷新通知与浏览器提醒状态', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const api = await setupWeeklyApp(page, {
    current: currentReview({ seenAt: '2026-12-21T01:30:00.000Z' }),
    reviews: [currentReview({ seenAt: '2026-12-21T01:30:00.000Z' }), previousReview()],
    notifications: [
      notificationItem({ id: 'notif-a', title: '喝水提醒' }),
      notificationItem({ id: 'notif-b', title: '开会提醒' }),
    ],
    notificationUnreadCount: 120,
  })

  await expect.poll(() => api.notificationsRequests).toBeGreaterThanOrEqual(1)
  await expect.poll(() => api.pushConfigRequests).toBeGreaterThanOrEqual(1)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)

  // 只有通知未读：菜单按钮同样出现未读圆点与「有未读内容」。
  const trigger = page.getByTestId('mobile-menu-trigger')
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单，有未读内容')
  await expect(page.getByTestId('mobile-menu-unread-dot')).toBeVisible()

  const menu = await openMobileMenu(page)
  await expect(menu.getByTestId('mobile-menu-weekly-unread')).toHaveCount(0)
  const badge = menu.getByTestId('mobile-menu-notifications-badge')
  await expect(badge).toHaveText('99+')
  await expect(menu.getByTestId('mobile-menu-notifications')).toHaveAttribute('data-unread', 'true')

  const notificationsBefore = api.notificationsRequests
  const pushConfigBefore = api.pushConfigRequests
  await menu.getByTestId('mobile-menu-notifications').click()
  await expect(menu).toHaveCount(0)

  // 通知面板打开（与菜单互斥：卸载后整页只剩通知这一个 dialog），并带出通知数据。
  const sheet = page.locator('[role="dialog"]').filter({ has: page.getByTestId('browser-push-section') })
  await expect(sheet).toBeVisible()
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  await expect(trigger).not.toBeFocused()
  expect(
    await page.evaluate(() => Boolean(document.querySelector('[data-testid="browser-push-section"]')?.closest('[role="dialog"]')?.contains(document.activeElement))),
  ).toBe(true)
  await expect(sheet.getByRole('heading', { name: '通知', exact: true })).toBeVisible()
  await expect(sheet.getByRole('button', { name: /^未读通知：喝水提醒/ })).toBeVisible()
  await expect(sheet.getByRole('button', { name: /^未读通知：开会提醒/ })).toBeVisible()
  // 复用通知刷新与 push 刷新逻辑。
  await expect.poll(() => api.notificationsRequests).toBeGreaterThan(notificationsBefore)
  await expect.poll(() => api.pushConfigRequests).toBeGreaterThan(pushConfigBefore)

  await sheet.getByRole('button', { name: '关闭通知' }).click()
  await expect(sheet).toBeHidden()
  // 只打开面板不会把通知标成已读：菜单按钮仍有未读点。
  await expect(trigger).toBeVisible()
  await expect(page.getByTestId('mobile-menu-unread-dot')).toBeVisible()
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单，有未读内容')

  await context.close()
})

test('19. 390px 菜单关闭：Enter 打开；关闭按钮 / Esc / 遮罩都关闭并回焦菜单按钮；长昵称截断不溢出', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const longName = '一个名字特别特别长的验收用户'
  const api = await setupWeeklyApp(page, { current: null, reviews: [], displayName: longName })
  await expect.poll(() => api.notificationsRequests).toBeGreaterThanOrEqual(1)

  const trigger = page.getByTestId('mobile-menu-trigger')
  // 无未读：aria-label 为「打开菜单」，没有圆点。
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单')
  await expect(trigger).toHaveAttribute('data-unread', 'false')
  await expect(page.getByTestId('mobile-menu-unread-dot')).toHaveCount(0)

  // 键盘可达：聚焦菜单按钮按 Enter 打开，焦点进入面板内第一个可操作元素（关闭按钮）。
  await trigger.focus()
  await page.keyboard.press('Enter')
  let menu = page.getByTestId('mobile-menu-sheet')
  await expect(menu).toBeVisible()
  await expect(trigger).toHaveAttribute('aria-expanded', 'true')
  const closeButton = menu.getByRole('button', { name: '关闭菜单' })
  await expect(closeButton).toBeFocused()
  await expect(menu.getByRole('heading', { name: longName })).toBeVisible()
  await expect(menu).toContainText('@weekly_e2e')
  await expect(menu.getByTestId('mobile-menu-weekly-unread')).toHaveCount(0)
  await expect(menu.getByTestId('mobile-menu-notifications-badge')).toHaveCount(0)

  // 没有未读时，菜单里除 @username 外不出现任何英文小字。
  const menuText = await menu.innerText()
  expect(menuText.replace('@weekly_e2e', '')).not.toMatch(/[A-Za-z]/)

  // 长昵称在 390px 内截断，不产生横向溢出；面板贴底，五个按钮（关闭 / 回顾 / 目标 / 通知 / 退出）都在屏内且高度 ≥44px。
  // 底部面板有 500ms 的滑入动画：等它的动画全部结束后再量真实布局，避免量到仍在视口下方滑动的中间帧。
  await page.waitForFunction(() => {
    const sheet = document.querySelector('[data-testid="mobile-menu-sheet"]')
    if (!sheet) return false
    const running = sheet.getAnimations({ subtree: true }).filter((animation) => animation.playState === 'running')
    return running.length === 0
  })
  const layout = await page.evaluate(() => {
    const menuEl = document.querySelector('[data-testid="mobile-menu-sheet"]')!
    const r = menuEl.getBoundingClientRect()
    const title = menuEl.querySelector('[data-slot="sheet-title"]')
    const buttons = Array.from(menuEl.querySelectorAll('button')).map((button) => {
      const b = button.getBoundingClientRect()
      return { left: b.left, right: b.right, top: b.top, bottom: b.bottom, height: b.height }
    })
    return {
      docOverflow: document.documentElement.scrollWidth - window.innerWidth,
      bodyOverflow: document.body.scrollWidth - window.innerWidth,
      menu: { left: r.left, right: r.right, top: r.top, bottom: r.bottom },
      menuOverflow: menuEl.scrollWidth - menuEl.clientWidth,
      title: title
        ? { clientWidth: title.clientWidth, scrollWidth: title.scrollWidth, right: title.getBoundingClientRect().right }
        : null,
      buttons,
    }
  })
  expect(layout.docOverflow).toBeLessThanOrEqual(1)
  expect(layout.bodyOverflow).toBeLessThanOrEqual(1)
  expect(layout.menu.left).toBeGreaterThanOrEqual(0)
  expect(layout.menu.right).toBeLessThanOrEqual(390)
  expect(layout.menu.bottom).toBeLessThanOrEqual(845)
  expect(layout.menu.bottom).toBeGreaterThanOrEqual(840)
  expect(layout.menuOverflow).toBeLessThanOrEqual(1)
  expect(layout.title).not.toBeNull()
  expect(layout.title!.scrollWidth).toBeGreaterThan(layout.title!.clientWidth)
  expect(layout.title!.right).toBeLessThanOrEqual(layout.menu.right)
  // 目标系统 v1 在「回顾」之后新增了「目标」入口，菜单按钮由 4 个变为 5 个。
  expect(layout.buttons).toHaveLength(5)
  for (const button of layout.buttons) {
    expect(button.left).toBeGreaterThanOrEqual(layout.menu.left)
    expect(button.right).toBeLessThanOrEqual(layout.menu.right + 1)
    expect(button.top).toBeGreaterThanOrEqual(layout.menu.top)
    expect(button.bottom).toBeLessThanOrEqual(layout.menu.bottom + 1)
    expect(button.height).toBeGreaterThanOrEqual(44)
  }

  // Esc 关闭 → 菜单卸载，焦点回到菜单按钮。
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await expect(page.locator('[data-slot="sheet-overlay"]')).toHaveCount(0)
  await expect(trigger).toBeFocused()
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')

  // 关闭按钮关闭 → 同样回焦菜单按钮。
  await trigger.click()
  menu = page.getByTestId('mobile-menu-sheet')
  await expect(menu).toBeVisible()
  await menu.getByRole('button', { name: '关闭菜单' }).click()
  await expect(menu).toHaveCount(0)
  await expect(trigger).toBeFocused()

  // 点击遮罩关闭 → 同样回焦菜单按钮。
  await trigger.click()
  menu = page.getByTestId('mobile-menu-sheet')
  await expect(menu).toBeVisible()
  await page.mouse.click(195, 80)
  await expect(menu).toHaveCount(0)
  await expect(trigger).toBeFocused()
  await expect(page.getByTestId('mobile-menu-unread-dot')).toHaveCount(0)

  await context.close()
})

test('20. 390px 菜单退出登录：通知未读徽标 2；点退出先关菜单再退出，回到未登录态（登录 / 注册 可见）', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const seen = currentReview({ seenAt: '2026-12-21T01:30:00.000Z' })
  const api = await setupWeeklyApp(page, {
    current: seen,
    reviews: [seen, previousReview()],
    notifications: [
      notificationItem({ id: 'notif-a', title: '喝水提醒' }),
      notificationItem({ id: 'notif-b', title: '开会提醒' }),
    ],
    notificationUnreadCount: 2,
  })
  await expect.poll(() => api.notificationsRequests).toBeGreaterThanOrEqual(1)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)

  const trigger = page.getByTestId('mobile-menu-trigger')
  await expect(trigger).toHaveAttribute('aria-label', '打开菜单，有未读内容')
  await expect(page.getByTestId('mobile-menu-unread-dot')).toBeVisible()

  const menu = await openMobileMenu(page)
  // 0 < 未读数 ≤ 99：徽标显示真实数字；回顾已读所以没有「新」。
  const badge = menu.getByTestId('mobile-menu-notifications-badge')
  await expect(badge).toHaveText('2')
  await expect(menu.getByTestId('mobile-menu-weekly-unread')).toHaveCount(0)
  await expect(menu.getByTestId('mobile-menu-weekly')).toHaveAttribute('data-unread', 'false')
  await expect(menu.getByTestId('mobile-menu-notifications')).toHaveAttribute('data-unread', 'true')

  await menu.getByTestId('mobile-menu-logout').click()
  await expect(menu).toHaveCount(0)

  // 退出流程（含 push best-effort 退订）结束后回到未登录态：页头是「登录」，欢迎区出现「登录 / 注册」。
  await expect(page.getByRole('button', { name: '登录 / 注册' })).toBeVisible({ timeout: 10_000 })
  await expect(page.getByRole('button', { name: '登录或注册' })).toBeVisible()
  await expect(page.getByTestId('mobile-menu-trigger')).toHaveCount(0)
  await expect(page.getByTestId('mobile-menu-sheet')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '退出登录' })).toHaveCount(0)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  expect(await page.evaluate((key) => localStorage.getItem(key), AUTH_KEY)).toBeNull()
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1)

  await context.close()
})

// ---------------------------------------------------------------------------
// 周报 LLM 点评（一寸点评）
// ---------------------------------------------------------------------------

test('21. 点评：打开周报自动 POST 一次，生成中显示「正在写点评…」，成功后显示「一寸点评」；关闭重开不再 POST', async ({ page }) => {
  let release: () => void = () => undefined
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
    commentaryHolds: { '2026-12-14': gate },
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()

  const block = sheet.getByTestId('weekly-review-commentary')
  await expect(block).toBeVisible()
  await expect(block).toHaveAttribute('data-state', 'loading')
  await expect(block.getByRole('heading', { name: '一寸点评' })).toBeVisible()
  await expect(sheet.getByTestId('weekly-commentary-loading')).toHaveText('正在写点评…')
  await expect.poll(() => api.commentaryRequests.length).toBe(1)
  expect(api.commentaryRequests[0]).toMatchObject({
    weekStart: '2026-12-14',
    method: 'POST',
    authorization: `Bearer ${TOKEN}`,
  })
  // 自动请求只发一次：加载中不重复 POST；周报统计与已读照常。
  await page.waitForTimeout(200)
  expect(api.commentaryRequests).toHaveLength(1)
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  await expect.poll(() => api.seenRequests.length).toBe(1)

  // 释放后显示点评正文与标题；正文在总结之后、主统计之前。
  release()
  const text = sheet.getByTestId('weekly-commentary-text')
  await expect(text).toHaveText(COMMENTARY_TEXTS['2026-12-14'])
  await expect(block).toHaveAttribute('data-state', 'ready')
  await expect(block).toHaveAttribute('data-source', 'llm')
  await expect(sheet.getByTestId('weekly-commentary-loading')).toHaveCount(0)
  const order = await page.evaluate(() => {
    const summary = document.querySelector('[data-testid="weekly-review-summary"]')
    const commentary = document.querySelector('[data-testid="weekly-review-commentary"]')
    const stats = document.querySelector('[data-testid="weekly-review-main-stats"]')
    if (!summary || !commentary || !stats) return null
    return {
      afterSummary: Boolean(summary.compareDocumentPosition(commentary) & Node.DOCUMENT_POSITION_FOLLOWING),
      beforeStats: Boolean(commentary.compareDocumentPosition(stats) & Node.DOCUMENT_POSITION_FOLLOWING),
    }
  })
  expect(order).toEqual({ afterSummary: true, beforeStats: true })
  // 只有标题与中文正文，无英文解释小字。
  expect(await block.innerText()).not.toMatch(/[A-Za-z]/)
  await page.waitForTimeout(250)
  expect(api.commentaryRequests).toHaveLength(1)

  // 关闭重开：已有 commentary（GET 带回 / 本地已知）→ 不再 POST，仍显示同一段点评。
  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await page.getByTestId('weekly-review-trigger').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-14'])
  await page.waitForTimeout(350)
  expect(api.commentaryRequests).toHaveLength(1)
})

test('22. 点评失败：显示「点评没有生成」+「重试」，周报统计 / 已读 / 切换正常；各周失败互不串，重试成功显示文本', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
    commentaryFailures: 1,
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  const block = sheet.getByTestId('weekly-review-commentary')
  await expect(block).toHaveAttribute('data-state', 'error')
  await expect(sheet.getByTestId('weekly-commentary-error')).toHaveText('点评没有生成')
  await expect(sheet.getByTestId('weekly-commentary-loading')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveCount(0)
  const retry = sheet.getByTestId('weekly-commentary-retry')
  await expect(retry).toBeVisible()
  await expect(retry).toContainText('重试')
  await expect.poll(() => api.commentaryRequests.length).toBe(1)
  // 失败后不会自动反复 POST；点评区文案只有中文，无英文解释小字。
  await page.waitForTimeout(300)
  expect(api.commentaryRequests).toHaveLength(1)
  expect(await block.innerText()).not.toMatch(/[A-Za-z]/)

  // 点评失败不影响周报统计、已读与切换能力。
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-main-stats')).toContainText('8 笔记录')
  await expect(sheet.getByTestId('weekly-review-exercise')).toContainText(/128\s*分钟/)
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  await expect.poll(() => api.seenRequests.length).toBe(1)
  await expect(page.getByTestId('weekly-review-banner')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-14')

  // 切到历史周：各周点评状态独立；让历史周也失败一次 → 只显示它自己的失败态。
  const past = (weekStart: string) => sheet.locator(`[data-testid="weekly-past-item"][data-week="${weekStart}"]`)
  api.commentaryFailuresRemaining = 1
  await past('2026-12-07').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-07')
  await expect(sheet.getByTestId('weekly-commentary-error')).toHaveText('点评没有生成')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveCount(0)
  await expect.poll(() => api.commentaryRequests.length).toBe(2)

  // 重试历史周成功。
  await sheet.getByTestId('weekly-commentary-retry').click()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-07'])
  await expect(block).toHaveAttribute('data-state', 'ready')
  await expect.poll(() => api.commentaryRequests.length).toBe(3)

  // 回到当前周：失败态仍在、可重试；不会自动再 POST，也不会带上历史周的点评。
  await sheet.getByTestId('weekly-back-to-current').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-14')
  await expect(sheet.getByTestId('weekly-commentary-error')).toHaveText('点评没有生成')
  await expect(sheet.getByTestId('weekly-commentary-retry')).toBeVisible()
  await expect(block).not.toContainText(COMMENTARY_TEXTS['2026-12-07'])
  await page.waitForTimeout(250)
  expect(api.commentaryRequests).toHaveLength(3)

  // 点击重试 → 成功显示当前周文本，失败态消失，统计与已读仍正常。
  await sheet.getByTestId('weekly-commentary-retry').click()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-14'])
  await expect(block).toHaveAttribute('data-state', 'ready')
  await expect(sheet.getByTestId('weekly-commentary-error')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-commentary-retry')).toHaveCount(0)
  await expect.poll(() => api.commentaryRequests.length).toBe(4)
  expect(api.commentaryRequests.map((item) => item.weekStart)).toEqual([
    '2026-12-14',
    '2026-12-07',
    '2026-12-07',
    '2026-12-14',
  ])
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-main-stats')).toContainText('8 笔记录')
  await expect(sheet.getByTestId('weekly-review-summary')).toContainText('这一周你花了 ¥356.00')
  await expect.poll(() => api.seenRequests.length).toBe(1)
})

test('23. 历史周点评：各自按 weekStart 请求、切换不串点评；旧周请求晚到也不覆盖当前周', async ({ page }) => {
  let releasePrevious: () => void = () => undefined
  const previousGate = new Promise<void>((resolve) => {
    releasePrevious = resolve
  })
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview(), olderReview()],
    commentaryHolds: { '2026-12-07': previousGate },
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  const block = sheet.getByTestId('weekly-review-commentary')
  const past = (weekStart: string) => sheet.locator(`[data-testid="weekly-past-item"][data-week="${weekStart}"]`)
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-14')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-14'])
  await expect.poll(() => api.commentaryRequests.map((item) => item.weekStart)).toEqual(['2026-12-14'])

  // 切到 12.07：自动请求该周点评；请求被挂起 → 只显示加载态，不沿用上一周的点评。
  await past('2026-12-07').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-07')
  await expect(block).toHaveAttribute('data-state', 'loading')
  await expect(sheet.getByTestId('weekly-commentary-loading')).toHaveText('正在写点评…')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveCount(0)
  await expect.poll(() => api.commentaryRequests.map((item) => item.weekStart)).toEqual(['2026-12-14', '2026-12-07'])
  expect(await block.innerText()).not.toContain(COMMENTARY_TEXTS['2026-12-14'])

  // 不等旧周返回，继续切到 11.30：立即请求 11.30 并显示它自己的点评。
  await past('2026-11-30').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-11-30')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-11-30'])
  await expect.poll(() => api.commentaryRequests.map((item) => item.weekStart)).toEqual([
    '2026-12-14',
    '2026-12-07',
    '2026-11-30',
  ])

  // 12.07 的旧请求晚到：当前仍停留在 11.30，点评不得被旧结果覆盖。
  releasePrevious()
  await page.waitForTimeout(350)
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-11-30')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-11-30'])
  await expect(block).not.toContainText(COMMENTARY_TEXTS['2026-12-07'])
  await expect(block).not.toContainText(COMMENTARY_TEXTS['2026-12-14'])

  // 回到 12.07：已拿到的点评直接显示，不再重复 POST；随后回到当前周同理。
  await past('2026-12-07').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-07')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-07'])
  await expect(block).not.toContainText(COMMENTARY_TEXTS['2026-11-30'])
  await sheet.getByTestId('weekly-back-to-current').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toHaveAttribute('data-week', '2026-12-14')
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-14'])
  await expect(block).not.toContainText(COMMENTARY_TEXTS['2026-12-07'])
  await page.waitForTimeout(300)
  expect(api.commentaryRequests.map((item) => item.weekStart)).toEqual(['2026-12-14', '2026-12-07', '2026-11-30'])
  await expect.poll(() => api.seenRequests.length).toBe(1)
})

test('24. 390px 点评：长点评（含换行）不横向溢出；区块只有中文标题 / 正文，无英文解释小字', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const longText = '这一周你认真记下了每一次支出、每一回锻炼和每一个安稳的夜晚，也在忙碌里给自己留了一点空。\n新的一周，不必急着赶路，按自己的节奏走，把想做的事一件一件放进日子里，把想见的人慢慢约起来；愿你在平凡的一周里，也能看见自己的用心与坚持，愿每一天都有可以期待的小事，也愿每一晚都能安心睡去。'
  const longReview = currentReview({
    summary: '这一周你花了 ¥12,345.60，锻炼了 12 次、共 1,280.5 分钟，睡了 7 晚、平均 8.2 小时，写下 4 条工作日志。',
    expense: { total: '12345.60', currency: 'CNY', count: 21, previous: { total: '9999.00', count: 12 } },
    exercise: { count: 12, minutes: '1280.5', previous: { count: 8, minutes: '1000' } },
    sleep: { nights: 7, averageHours: '8.2', previous: { nights: 6, averageHours: '7.1' } },
    workLog: { entries: 4, tasks: 18 },
  })
  const api = await setupWeeklyApp(page, {
    current: longReview,
    reviews: [longReview, previousReview(), olderReview()],
    displayName: '一个名字特别特别长的验收用户',
    commentaryTexts: { '2026-12-14': longText },
  })

  const menu = await openMobileMenu(page)
  await menu.getByTestId('mobile-menu-weekly').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  const block = sheet.getByTestId('weekly-review-commentary')
  const text = sheet.getByTestId('weekly-commentary-text')
  await expect(block).toBeVisible()
  await expect(text).toHaveText(longText)
  await expect.poll(() => api.commentaryRequests.length).toBe(1)
  // 等抽屉与点评入场动画结束再量真实布局。
  await page.waitForTimeout(650)

  const layout = await page.evaluate(() => {
    const rect = (el: Element | null) => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, width: r.width }
    }
    const sheetEl = document.querySelector('[data-testid="weekly-review-sheet"]')
    const scroll = sheetEl ? sheetEl.querySelector('.chat-scroll') : null
    const blockEl = document.querySelector('[data-testid="weekly-review-commentary"]')
    const textEl = document.querySelector('[data-testid="weekly-commentary-text"]')
    return {
      docOverflow: document.documentElement.scrollWidth - window.innerWidth,
      sheet: rect(sheetEl),
      sheetOverflow: sheetEl ? sheetEl.scrollWidth - sheetEl.clientWidth : 0,
      scrollOverflow: scroll ? scroll.scrollWidth - scroll.clientWidth : 0,
      block: rect(blockEl),
      blockOverflow: blockEl ? blockEl.scrollWidth - blockEl.clientWidth : 0,
      text: rect(textEl),
      textOverflow: textEl ? textEl.scrollWidth - textEl.clientWidth : 0,
      whiteSpace: textEl ? getComputedStyle(textEl).whiteSpace : '',
      textContent: textEl ? textEl.textContent : '',
      visibleText: blockEl ? (blockEl as HTMLElement).innerText : '',
    }
  })
  expect(layout.docOverflow).toBeLessThanOrEqual(1)
  expect(layout.sheet).not.toBeNull()
  expect(layout.sheetOverflow).toBeLessThanOrEqual(1)
  expect(layout.scrollOverflow).toBeLessThanOrEqual(1)
  expect(layout.block).not.toBeNull()
  expect(layout.block!.left).toBeGreaterThanOrEqual(layout.sheet!.left)
  expect(layout.block!.right).toBeLessThanOrEqual(layout.sheet!.right + 1)
  expect(layout.blockOverflow).toBeLessThanOrEqual(1)
  expect(layout.text).not.toBeNull()
  expect(layout.text!.right).toBeLessThanOrEqual(layout.sheet!.right)
  expect(layout.textOverflow).toBeLessThanOrEqual(1)
  // 保留换行（whitespace-pre-wrap）；可见文案只有中文标题 + 正文。
  expect(layout.whiteSpace).toBe('pre-wrap')
  expect(layout.textContent).toContain('\n新的一周')
  expect(layout.visibleText).toContain('一寸点评')
  expect(layout.visibleText).toContain('新的一周，不必急着赶路')
  expect(layout.visibleText).not.toMatch(/[A-Za-z]/)

  await context.close()
})

test('25. 已有点评：打开周报直接显示，不再 POST；没有点评的历史周仍各自按需请求', async ({ page }) => {
  const existing: WeeklyReviewCommentary = {
    text: '这一周你已经读过这段点评了。\n新的一周，继续从容。',
    source: 'llm',
    model: 'mock-llm',
    createdAt: COMMENTARY_CREATED_AT,
  }
  const api = await setupWeeklyApp(page, {
    current: currentReview({ commentary: existing }),
    reviews: [currentReview({ commentary: existing }), previousReview()],
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(existing.text)
  await expect(sheet.getByTestId('weekly-review-commentary')).toHaveAttribute('data-state', 'ready')
  await page.waitForTimeout(350)
  expect(api.commentaryRequests).toEqual([])
  expect(api.seenRequests).toHaveLength(1)

  // 关闭重开：GET 仍带 commentary → 依旧不 POST。
  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await page.getByTestId('weekly-review-trigger').click()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(existing.text)
  await page.waitForTimeout(300)
  expect(api.commentaryRequests).toEqual([])

  // 切到没有点评的历史周：只为该周请求一次，已有当前周点评不重复请求。
  await sheet.locator('[data-testid="weekly-past-item"][data-week="2026-12-07"]').click()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(COMMENTARY_TEXTS['2026-12-07'])
  await expect.poll(() => api.commentaryRequests.map((item) => item.weekStart)).toEqual(['2026-12-07'])
  // 返回当前：仍显示原有点评，不发起请求。
  await sheet.getByTestId('weekly-back-to-current').click()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(existing.text)
  await page.waitForTimeout(250)
  expect(api.commentaryRequests.map((item) => item.weekStart)).toEqual(['2026-12-07'])
})

test('26. fallback 点评：正常展示并在未落库时保留；按纯文本渲染（尖括号不解析、保留换行），重开不再 POST', async ({ page }) => {
  const api = await setupWeeklyApp(page, {
    current: currentReview(),
    reviews: [currentReview(), previousReview()],
    commentaryTexts: { '2026-12-14': FALLBACK_COMMENTARY_TEXT },
    commentarySource: 'fallback',
    persistCommentary: false,
  })

  await page.getByTestId('weekly-review-banner').click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  const block = sheet.getByTestId('weekly-review-commentary')
  const text = sheet.getByTestId('weekly-commentary-text')
  await expect(text).toHaveText(FALLBACK_COMMENTARY_TEXT)
  await expect(block).toHaveAttribute('data-source', 'fallback')
  await expect(block).toHaveAttribute('data-state', 'ready')
  const rendered = await page.evaluate(() => {
    const textEl = document.querySelector('[data-testid="weekly-commentary-text"]')
    const blockEl = document.querySelector('[data-testid="weekly-review-commentary"]')
    return {
      raw: textEl ? textEl.textContent : '',
      textMarkupNodes: textEl ? textEl.querySelectorAll('b, strong, img, script').length : -1,
      blockMarkupNodes: blockEl ? blockEl.querySelectorAll('b, strong, img, script').length : -1,
      whiteSpace: textEl ? getComputedStyle(textEl).whiteSpace : '',
    }
  })
  expect(rendered.raw).toBe(FALLBACK_COMMENTARY_TEXT)
  expect(rendered.textMarkupNodes).toBe(0)
  expect(rendered.blockMarkupNodes).toBe(0)
  expect(rendered.whiteSpace).toBe('pre-wrap')
  await expect.poll(() => api.commentaryRequests.length).toBe(1)

  // fallback 不落库：关闭重开时 GET 返回 commentary=null，仍保留同一份点评且不重复 POST。
  await sheet.getByTestId('weekly-close').click()
  await expect(sheet).toBeHidden()
  await page.getByTestId('weekly-review-trigger').click()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-commentary-text')).toHaveText(FALLBACK_COMMENTARY_TEXT)
  await page.waitForTimeout(350)
  expect(api.commentaryRequests).toHaveLength(1)
})
